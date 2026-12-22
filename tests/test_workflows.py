"""Checks of the GitHub Actions workflows and of the guides that name them (ARCHITECTURE.md §12, §14).

The scrape workflow is checked by what it does: its step conditions are evaluated for every way a run can
go, its restore and commit scripts run in a temporary git repository, and its scrape script runs with a
stand-in for `python` that records the arguments it gets.
"""

from __future__ import annotations

import functools
import math
import os
import re
import subprocess
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from skywatch.config import SECRET_ENV_VARS, load_settings
from skywatch.paths import ROOT, SETTINGS_PATH

WORKFLOWS = ROOT / ".github" / "workflows"
SCRAPE = "scrape-and-deploy.yml"
CI = "ci.yml"
GUARD_VARS = ("SKYWATCH_ALLOW_LIVE", "RUNNER_ENVIRONMENT", "ACT")
MAIN = "refs/heads/main"
BRANCH = "refs/heads/topic"
MANUAL = {"dry_run": False, "send_alerts": True}
DRY_RUN = {"dry_run": True, "send_alerts": True}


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


def only(found: list[dict[str, Any]], what: str) -> dict[str, Any]:
    assert len(found) == 1, f"expected exactly one step {what}, found {len(found)}"
    return found[0]


def step_named(doc: dict[str, Any], needle: str) -> dict[str, Any]:
    found = [s for _, s in steps(doc) if needle.lower() in str(s.get("name", "")).lower()]
    return only(found, f"named like {needle!r}")


def step_with_id(doc: dict[str, Any], step_id: str) -> dict[str, Any]:
    return only([s for _, s in steps(doc) if s.get("id") == step_id], f"with id {step_id!r}")


def step_using(doc: dict[str, Any], action: str) -> dict[str, Any]:
    return only([s for _, s in steps(doc) if str(s.get("uses", "")).startswith(f"{action}@")], f"using {action}")


def step_running(doc: dict[str, Any], script: str) -> dict[str, Any]:
    return only([s for _, s in steps(doc) if str(s.get("run", "")).strip() == script], f"running {script!r}")


def scrape_job_steps(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """The eleven steps of job `scrape`, in their order (§12.1)."""
    return [
        step_using(doc, "actions/checkout"),
        step_using(doc, "actions/setup-python"),
        step_running(doc, "python -m pip install -r requirements.txt"),
        step_with_id(doc, "scrape"),
        step_named(doc, "restore"),
        step_named(doc, "commit"),
        step_using(doc, "actions/setup-node"),
        step_running(doc, "npm ci"),
        step_running(doc, "npm run build"),
        step_with_id(doc, "pages"),
        step_named(doc, "fail the job"),
    ]


@pytest.fixture(scope="module")
def scrape() -> dict[str, Any]:
    return load(SCRAPE)


@pytest.fixture(scope="module")
def ci() -> dict[str, Any]:
    return load(CI)


# ---------------------------------------------------------------- expressions and step conditions
# Just enough of GitHub's expression language for the conditions and env values of these workflows:
# string literals, whole numbers, true, false, null, property paths, the four status functions, ! == != &&
# || and parentheses. Anything else fails the test instead of being guessed.
_TOKEN = re.compile(r"\s*(?:'(?:[^']|'')*'|\d+|==|!=|&&|\|\||!|\(|\)|[A-Za-z_][\w.-]*(?:\(\))?)")
_OPERATORS = ("==", "!=", "&&", "||", "!", "(", ")")
_STATUS_CHECK = re.compile(r"\b(?:success|failure|always|cancelled)\(\)")


def truthy(value: Any) -> bool:
    """GitHub's falsy values are false, 0, -0, "", null and NaN."""
    if isinstance(value, float) and math.isnan(value):
        return False
    return bool(value)


def loose_equal(left: Any, right: Any) -> bool:
    """GitHub compares values of one type directly (strings without regard to case), others as numbers."""
    if type(left) is type(right):
        return left.casefold() == right.casefold() if isinstance(left, str) else left == right
    return _number(left) == _number(right)


def _number(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (bool, int, float)):
        return float(value)
    if isinstance(value, str):
        if not value.strip():
            return 0.0
        try:
            return float(value)
        except ValueError:
            return math.nan
    return math.nan


class Expression:
    """One expression, evaluated against a context and the results of the status functions."""

    def __init__(self, text: str, context: Mapping[str, Any], status: Mapping[str, bool]) -> None:
        self.context = context
        self.status = status
        self.tokens: list[str] = []
        text = text.strip()
        pos = 0
        while pos < len(text):
            match = _TOKEN.match(text, pos)
            assert match, f"unsupported expression: {text!r}"
            self.tokens.append(match.group().strip())
            pos = match.end()

    def value(self) -> Any:
        result = self._or()
        assert not self.tokens, f"unexpected {self.tokens[0]!r}"
        return result

    def _take(self, *options: str) -> str | None:
        if self.tokens and self.tokens[0] in options:
            return self.tokens.pop(0)
        return None

    def _or(self) -> Any:
        left = self._and()
        while self._take("||"):
            right = self._and()
            left = left if truthy(left) else right
        return left

    def _and(self) -> Any:
        left = self._compare()
        while self._take("&&"):
            right = self._compare()
            left = right if truthy(left) else left
        return left

    def _compare(self) -> Any:
        left = self._unary()
        while op := self._take("==", "!="):
            left = loose_equal(left, self._unary()) == (op == "==")
        return left

    def _unary(self) -> Any:
        if self._take("!"):
            return not truthy(self._unary())
        return self._primary()

    def _primary(self) -> Any:
        if self._take("("):
            result = self._or()
            assert self._take(")"), "missing )"
            return result
        assert self.tokens and self.tokens[0] not in _OPERATORS, f"unexpected {self.tokens[:1]}"
        token = self.tokens.pop(0)
        if token.startswith("'"):
            return token[1:-1].replace("''", "'")
        if token.isdigit():
            return int(token)
        if token in ("true", "false"):
            return token == "true"
        if token == "null":
            return None
        if token.endswith("()"):
            return self.status[token[:-2]]
        node: Any = self.context
        for part in token.split("."):
            node = node.get(part) if isinstance(node, Mapping) else None
        return node


def condition_holds(condition: str | None, context: Mapping[str, Any], *, failed: bool) -> bool:
    """Whether a step or a job with this `if:` runs. GitHub adds success() when no status function is named."""
    text = (condition or "").strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    if not text:
        return not failed
    status = {"success": not failed, "failure": failed, "always": True, "cancelled": False}
    holds = truthy(Expression(text, context, status).value())
    return holds if _STATUS_CHECK.search(text) else holds and not failed


def render(value: Any) -> str:
    """How GitHub writes the value of an expression into a string."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def interpolate(text: Any, context: Mapping[str, Any]) -> str:
    return re.sub(r"\$\{\{(.*?)\}\}", lambda m: render(Expression(m.group(1), context, {}).value()), str(text))


@pytest.mark.parametrize(
    ("expression", "inputs", "expected"),
    [
        ("inputs.dry_run != true", {}, True),
        ("inputs.dry_run != true", {"dry_run": True}, False),
        ("inputs.dry_run == 'true'", {"dry_run": True}, False),
        ("github.ref == 'REFS/HEADS/MAIN'", {}, True),
        ("steps.scrape.outputs.ran == 'true'", {}, False),
        ("!cancelled() && (inputs.dry_run || 'none')", {}, "none"),
        ("github.run_attempt != 1", {}, False),
    ],
)
def test_expressions_follow_github_rules(expression: str, inputs: dict[str, Any], expected: Any) -> None:
    # Values of different types compare as numbers (null is 0, true is 1, a string that is no number is
    # NaN), strings compare without regard to case, and && and || return one of their operands. A
    # scheduled run has no inputs, so there inputs.dry_run is null. github.run_attempt is a string.
    context = {"github": {"ref": MAIN, "run_attempt": "1"}, "inputs": inputs, "steps": {"scrape": {"outputs": {}}}}
    assert Expression(expression, context, {"cancelled": False}).value() == expected


def simulate(
    doc: dict[str, Any],
    *,
    event: str,
    inputs: Mapping[str, Any],
    ref: str,
    outcome: str,
    ran: str | None,
    attempt: str = "1",
    failing: tuple[dict[str, Any], ...] = (),
) -> tuple[list[dict[str, Any]], bool]:
    """The steps of job `scrape` that run and whether job `deploy` runs, for one result of the scrape step.

    `ran` is the step output that the CLI writes (None when it wrote none), and `attempt` is "2" for the
    first re-run of a workflow run. The step "Fail the job" and the steps in `failing` fail when they run;
    every other step succeeds.
    """
    github = {"event_name": event, "ref": ref, "run_attempt": attempt}
    results: dict[str, Any] = {"scrape": {"outcome": outcome, "outputs": {} if ran is None else {"ran": ran}}}
    context = {"github": github, "inputs": dict(inputs), "steps": results}
    fail_step = step_named(doc, "fail the job")
    failed = False
    taken: list[dict[str, Any]] = []
    for step in doc["jobs"]["scrape"]["steps"]:
        if not condition_holds(step.get("if"), context, failed=failed):
            continue
        taken.append(step)
        if step.get("id") == "scrape":
            failed = failed or (outcome == "failure" and step.get("continue-on-error") is not True)
        elif step is fail_step or any(step is s for s in failing):
            failed = True
        elif step.get("id") == "pages":
            results["pages"] = {"outcome": "success", "outputs": {"artifact_id": "artifact-1"}}
    outputs = {name: interpolate(value, context) for name, value in doc["jobs"]["scrape"]["outputs"].items()}
    needs = {"scrape": {"outputs": outputs}}
    deployed = condition_holds(doc["jobs"]["deploy"]["if"], {"github": github, "needs": needs}, failed=failed)
    return taken, deployed


def what_runs(doc: dict[str, Any], taken: list[dict[str, Any]], deployed: bool) -> set[str]:
    """The groups of steps that ran, and "deploy" when the deploy job ran."""
    groups = {
        "restore": [step_named(doc, "restore")],
        "commit": [step_named(doc, "commit")],
        "build": scrape_job_steps(doc)[6:10],
        "fail": [step_named(doc, "fail the job")],
    }
    observed = {"deploy"} if deployed else set()
    for group, members in groups.items():
        flags = {any(member is step for step in taken) for member in members}
        assert len(flags) == 1, f"the steps of {group!r} do not run together"
        if flags.pop():
            observed.add(group)
    return observed


# Every way a run can go: event, inputs, ref, scrape outcome, the `ran` output, and what runs besides the
# four unconditional steps. "Crash after ran=true" also stands for a refused state file and for a scrape
# step ended by its timeout, because the later steps see the same outcome and output.
CASES = {
    "scheduled, not due": ("schedule", {}, MAIN, "success", "false", ""),
    "scheduled, scraped": ("schedule", {}, MAIN, "success", "true", "commit build deploy"),
    "manual, scraped": ("workflow_dispatch", MANUAL, MAIN, "success", "true", "commit build deploy"),
    "manual dry run": ("workflow_dispatch", DRY_RUN, MAIN, "success", "true", "build deploy"),
    "crash after ran=true": ("schedule", {}, MAIN, "failure", "true", "restore commit build fail deploy"),
    "crash in a dry run": ("workflow_dispatch", DRY_RUN, MAIN, "failure", "true", "restore build fail deploy"),
    "crash before ran=true": ("schedule", {}, MAIN, "failure", None, "restore build fail deploy"),
    "manual run on a branch": ("workflow_dispatch", MANUAL, BRANCH, "success", "true", "build"),
    "crash on a branch": ("workflow_dispatch", DRY_RUN, BRANCH, "failure", "true", "restore build fail"),
}

# "Re-run jobs" in GitHub keeps the event, and every re-run asks the gate. The first attempt has just
# committed its record, so the gate says "not due", and the re-run must still publish.
RERUNS = {
    "scheduled, not due": "build deploy",
    "scheduled, scraped": "commit build deploy",
    "manual, scraped": "commit build deploy",
    "crash after ran=true": "restore commit build fail deploy",
    "manual run on a branch": "build",
}


@pytest.mark.parametrize("case", list(CASES))
def test_steps_that_run_in_each_case(scrape: dict[str, Any], case: str) -> None:
    event, inputs, ref, outcome, ran, expected = CASES[case]
    taken, deployed = simulate(scrape, event=event, inputs=inputs, ref=ref, outcome=outcome, ran=ran)
    assert all(any(step is t for t in taken) for step in scrape_job_steps(scrape)[:4])
    assert what_runs(scrape, taken, deployed) == set(expected.split())


@pytest.mark.parametrize("case", list(RERUNS))
def test_steps_that_run_when_a_run_is_started_again(scrape: dict[str, Any], case: str) -> None:
    event, inputs, ref, outcome, ran, _ = CASES[case]
    taken, deployed = simulate(scrape, event=event, inputs=inputs, ref=ref, outcome=outcome, ran=ran, attempt="2")
    assert what_runs(scrape, taken, deployed) == set(RERUNS[case].split())


@pytest.mark.parametrize(("event", "inputs"), [("schedule", {}), ("workflow_dispatch", MANUAL)])
def test_a_failed_build_commits_the_data_and_the_re_run_publishes_it(
    scrape: dict[str, Any], event: str, inputs: dict[str, Any]
) -> None:
    npm_ci = step_running(scrape, "npm ci")
    run = {"event": event, "inputs": inputs, "ref": MAIN, "outcome": "success"}
    taken, deployed = simulate(scrape, **run, ran="true", failing=(npm_ci,))
    assert any(step is step_named(scrape, "commit") for step in taken)
    assert not deployed
    # The second attempt: the gate reads the record that the first one committed.
    taken, deployed = simulate(scrape, **run, ran="false", attempt="2")
    assert what_runs(scrape, taken, deployed) == {"build", "deploy"}


def test_a_failed_restore_skips_the_commit_and_the_build(scrape: dict[str, Any]) -> None:
    # The later steps carry the implicit success(), so a failed restore would skip the commit of the
    # run's ERROR record. That is why the restore script must not fail.
    restore = step_named(scrape, "restore")
    taken, deployed = simulate(
        scrape, event="schedule", inputs={}, ref=MAIN, outcome="failure", ran="true", failing=(restore,)
    )
    assert what_runs(scrape, taken, deployed) == {"restore"}


def test_commit_condition_does_not_test_the_scrape_outcome(scrape: dict[str, Any]) -> None:
    # A run that wrote ran=true commits data/ also when it failed afterwards.
    assert "outcome" not in step_named(scrape, "commit")["if"]


def test_scrape_job_has_these_steps_in_this_order(scrape: dict[str, Any]) -> None:
    assert scrape["jobs"]["scrape"]["steps"] == scrape_job_steps(scrape)


# ---------------------------------------------------------------- the restore script
class ScratchRepo:
    """A temporary git repository that ignores the user's git configuration."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="SkyWatch test",
            GIT_AUTHOR_EMAIL="test@example.invalid",
            GIT_COMMITTER_NAME="SkyWatch test",
            GIT_COMMITTER_EMAIL="test@example.invalid",
        )
        root.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> None:
        proc = subprocess.run(["git", *args], cwd=self.root, env=self.env, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"git {' '.join(args)}: {proc.stderr}"

    def bash(self, script: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-eo", "pipefail", "-c", script],
            cwd=self.root, env=self.env, capture_output=True, text=True, check=False,
        )

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def files(self, rel: str) -> list[str]:
        base = self.root / rel
        return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()) if base.exists() else []

    def commit_all(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "snapshot")


@pytest.fixture
def repo(tmp_path: Path) -> ScratchRepo:
    return ScratchRepo(tmp_path / "repo")


@pytest.fixture(scope="module")
def restore_script(scrape: dict[str, Any]) -> str:
    return step_named(scrape, "restore")["run"]


def test_restore_script_restores_tracked_bundles_and_keeps_data(repo: ScratchRepo, restore_script: str) -> None:
    repo.write("data/telemetry.json", "committed telemetry\n")
    repo.write("web/public/data/summary.json", "committed summary\n")
    repo.write("web/public/data/nations/IS.json", "committed IS\n")
    repo.write("web/public/favicon.svg", "committed icon\n")
    repo.commit_all()
    # What a failed run leaves behind, plus changes outside data/ and web/public/data/.
    repo.write("data/telemetry.json", "ERROR record\n")
    repo.write("data/state/offers.json", "what the run learned\n")
    repo.write("web/public/data/summary.json", "half-written summary\n")
    (repo.root / "web/public/data/nations/IS.json").unlink()
    repo.write("web/public/data/nations/PE.json", "added bundle\n")
    repo.write("web/public/favicon.svg", "edited icon\n")
    repo.write("web/public/notes.txt", "untracked note\n")

    proc = repo.bash(restore_script)

    assert proc.returncode == 0, proc.stderr
    assert repo.files("web/public/data") == ["nations/IS.json", "summary.json"]
    assert repo.read("web/public/data/summary.json") == "committed summary\n"
    assert repo.read("web/public/data/nations/IS.json") == "committed IS\n"
    assert repo.read("data/telemetry.json") == "ERROR record\n"
    assert repo.read("data/state/offers.json") == "what the run learned\n"
    assert repo.read("web/public/favicon.svg") == "edited icon\n"
    assert repo.read("web/public/notes.txt") == "untracked note\n"


@pytest.mark.parametrize("record", [True, False], ids=["with a record", "without a record"])
@pytest.mark.parametrize("reset", [False, True], ids=["normal", "first run after a reset"])
def test_restore_script_gives_the_page_the_record_of_the_failed_run(
    repo: ScratchRepo, restore_script: str, reset: bool, record: bool
) -> None:
    before = "record of the run before\n"
    if not reset:  # --reset-history deletes data/telemetry.json and leaves the bundles
        repo.write("data/telemetry.json", "a damaged record, which a run refuses\n")
    repo.write("web/public/data/telemetry.json", before)
    repo.write("web/public/data/summary.json", "committed summary\n")
    repo.commit_all()
    if record:
        repo.write("data/telemetry.json", "ERROR record\n")
    repo.write("web/public/data/telemetry.json", "half-written\n")

    proc = repo.bash(restore_script)

    assert proc.returncode == 0, proc.stderr
    assert repo.read("web/public/data/telemetry.json") == ("ERROR record\n" if record else before)
    assert repo.read("web/public/data/summary.json") == "committed summary\n"
    assert (repo.root / "data/telemetry.json").exists() == (record or not reset)


@pytest.mark.parametrize("bundles_written", [True, False], ids=["new bundles", "no directory"])
def test_restore_script_passes_while_no_bundle_is_tracked(
    repo: ScratchRepo, restore_script: str, bundles_written: bool
) -> None:
    repo.write("data/telemetry.json", "committed telemetry\n")
    repo.commit_all()
    repo.write("data/telemetry.json", "ERROR record\n")
    repo.write("data/state/offers.json", "what the run learned\n")
    if bundles_written:
        repo.write("web/public/data/summary.json", "new summary\n")
        repo.write("web/public/data/nations/IS.json", "new IS\n")

    proc = repo.bash(restore_script)

    assert proc.returncode == 0, proc.stderr
    assert repo.files("web/public/data") == []
    assert repo.read("data/telemetry.json") == "ERROR record\n"
    assert repo.read("data/state/offers.json") == "what the run learned\n"


# ---------------------------------------------------------------- the commit script
@pytest.fixture
def fresh(tmp_path: Path, repo: ScratchRepo) -> ScratchRepo:
    """A clone before the first scrape: `origin` has a main branch and no file under data/ or web/public/data/."""
    origin = tmp_path / "origin.git"
    repo.write("README.md", "SkyWatch\n")
    repo.write(".gitignore", "data/demo/\n")
    repo.commit_all()
    repo.git("clone", "-q", "--bare", ".", str(origin))
    repo.git("remote", "add", "origin", str(origin))
    return repo


@pytest.fixture(scope="module")
def commit_script(scrape: dict[str, Any]) -> str:
    # The waits between failed pushes would only slow a failing test down.
    return "sleep() { :; }\n" + step_named(scrape, "commit")["run"]


def pushed(repo: ScratchRepo) -> list[str]:
    """The files on the main branch of `origin`."""
    proc = subprocess.run(
        ["git", "--git-dir", str(repo.root.parent / "origin.git"), "ls-tree", "-r", "--name-only", "main"],
        env=repo.env, capture_output=True, text=True, check=True,
    )
    return proc.stdout.splitlines()


def test_a_crash_of_the_first_run_leaves_its_record(
    fresh: ScratchRepo, restore_script: str, commit_script: str
) -> None:
    # Without the record the gate would find no run that counts, and every hourly run would scrape again.
    fresh.write("data/telemetry.json", "ERROR record\n")
    fresh.write("data/state/offers.json", "what the run learned\n")
    fresh.write("web/public/data/summary.json", "half-written summary\n")
    for script in (restore_script, commit_script):
        proc = fresh.bash(script)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert pushed(fresh) == [".gitignore", "README.md", "data/state/offers.json", "data/telemetry.json"]


def test_a_first_run_that_saved_nothing_commits_nothing(
    fresh: ScratchRepo, restore_script: str, commit_script: str
) -> None:
    for script in (restore_script, commit_script):
        proc = fresh.bash(script)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "No data changes to commit." in proc.stdout
    assert pushed(fresh) == [".gitignore", "README.md"]


def test_a_failed_run_commits_its_record_for_the_gate_and_for_the_page(
    fresh: ScratchRepo, restore_script: str, commit_script: str
) -> None:
    for path in ("data/telemetry.json", "web/public/data/telemetry.json", "web/public/data/summary.json"):
        fresh.write(path, "good run\n")
    assert fresh.bash(commit_script).returncode == 0
    fresh.write("data/telemetry.json", "ERROR record\n")
    fresh.write("web/public/data/summary.json", "half-written\n")
    # Another commit came first, so the push needs the pull with its clean working tree.
    other = fresh.root.parent / "other"
    fresh.git("clone", "-q", str(fresh.root.parent / "origin.git"), str(other))
    (other / "README.md").write_text("edited meanwhile\n", encoding="utf-8")
    fresh.git("-C", str(other), "commit", "-q", "-am", "edit")
    fresh.git("-C", str(other), "push", "-q", "origin", "main")
    for script in (restore_script, commit_script):
        proc = fresh.bash(script)
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "Pushed the data commit (attempt 1)." in proc.stdout
    fresh.git("-C", str(other), "pull", "-q")
    texts = {path: (other / path).read_text(encoding="utf-8") for path in pushed(fresh) if path != ".gitignore"}
    assert texts == {
        "README.md": "edited meanwhile\n",
        "data/telemetry.json": "ERROR record\n",
        "web/public/data/summary.json": "good run\n",
        "web/public/data/telemetry.json": "ERROR record\n",
    }


def test_a_good_run_commits_state_and_bundles_and_drops_removed_ones(fresh: ScratchRepo, commit_script: str) -> None:
    fresh.write("data/telemetry.json", "first record\n")
    fresh.write("data/demo/telemetry.json", "demo record\n")
    fresh.write("web/public/data/nations/IS.json", "IS\n")
    fresh.write("web/public/data/nations/PE.json", "PE\n")
    assert fresh.bash(commit_script).returncode == 0
    base = [".gitignore", "README.md", "data/telemetry.json", "web/public/data/nations/IS.json"]
    assert pushed(fresh) == [*base, "web/public/data/nations/PE.json"]
    (fresh.root / "web/public/data/nations/PE.json").unlink()
    assert fresh.bash(commit_script).returncode == 0
    assert pushed(fresh) == base


# ---------------------------------------------------------------- the scrape step
STUB_PYTHON = '#!/bin/sh\nprintf "%s\\n" "${SKYWATCH_DASHBOARD_URL-}" "$@" > "$CALL_FILE"\n'


def scrape_env(
    doc: dict[str, Any],
    *,
    event: str,
    inputs: Mapping[str, Any],
    repository: str = "Example-Owner/SkyWatch",
    dashboard_url: str | None = None,
    attempt: str = "1",
) -> dict[str, str]:
    """The environment of the scrape step on a runner: its env block as GitHub renders it, and the repository."""
    context = {
        "github": {"event_name": event, "run_attempt": attempt},
        "inputs": dict(inputs),
        "vars": {} if dashboard_url is None else {"SKYWATCH_DASHBOARD_URL": dashboard_url},
    }
    env = {name: interpolate(value, context) for name, value in step_with_id(doc, "scrape")["env"].items()}
    return {**env, "GITHUB_REPOSITORY": repository, "GITHUB_REPOSITORY_OWNER": repository.partition("/")[0]}


@functools.cache
def local_bash_major() -> int:
    proc = subprocess.run(["bash", "-c", 'echo "${BASH_VERSINFO[0]}"'], capture_output=True, text=True, check=True)
    return int(proc.stdout)


def for_local_bash(script: str) -> str:
    """The script as the local bash can run it.

    macOS ships bash 3.2, which lacks the ${name,,} lowercasing of bash 4 (GitHub's runners have bash 5).
    On an older bash each ${name,,} becomes the same lowercasing with tr; on bash 4 or later the script
    runs unchanged.
    """
    if local_bash_major() >= 4:
        return script
    return re.sub(
        r"\$\{(\w+),,\}", lambda m: f"$(printf '%s' \"${{{m.group(1)}}}\" | tr '[:upper:]' '[:lower:]')", script
    )


def run_scrape_script(script: str, env: Mapping[str, str], tmp_path: Path) -> tuple[str, list[str]]:
    """Runs the script with `python` replaced by a stub; returns the dashboard URL it saw and its arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "python"
    stub.write_text(STUB_PYTHON, encoding="utf-8")
    stub.chmod(0o755)
    call_file = tmp_path / "call.txt"
    proc = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", for_local_bash(script)],
        env={**env, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "CALL_FILE": str(call_file)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    url, *args = call_file.read_text(encoding="utf-8").splitlines()
    return url, args


@pytest.mark.parametrize(
    ("event", "inputs", "attempt", "flags"),
    [
        ("schedule", {}, "1", ["--if-due"]),
        ("schedule", {}, "2", ["--if-due"]),
        ("workflow_dispatch", MANUAL, "1", []),
        ("workflow_dispatch", MANUAL, "2", ["--if-due"]),
        ("workflow_dispatch", MANUAL, "10", ["--if-due"]),
        ("workflow_dispatch", DRY_RUN, "1", ["--dry-run"]),
        ("workflow_dispatch", DRY_RUN, "2", ["--if-due", "--dry-run"]),
        ("workflow_dispatch", {"dry_run": False, "send_alerts": False}, "1", ["--no-alerts"]),
    ],
)
def test_cli_flags_follow_the_event_the_attempt_and_the_inputs(
    scrape: dict[str, Any], tmp_path: Path, event: str, inputs: dict[str, Any], attempt: str, flags: list[str]
) -> None:
    env = scrape_env(scrape, event=event, inputs=inputs, attempt=attempt)
    _, args = run_scrape_script(step_with_id(scrape, "scrape")["run"], env, tmp_path)
    assert args == ["-m", "skywatch.run", *flags]


@pytest.mark.parametrize(
    ("repository", "dashboard_url", "expected"),
    [
        ("Example-Owner/SkyWatch", None, "https://example-owner.github.io/SkyWatch/"),
        ("Example-Owner/Example-Owner.github.io", None, "https://example-owner.github.io/"),
        ("Example-Owner/SkyWatch", "https://deals.example.org/", "https://deals.example.org/"),
    ],
)
def test_scrape_script_exports_the_dashboard_url(
    scrape: dict[str, Any], tmp_path: Path, repository: str, dashboard_url: str | None, expected: str
) -> None:
    env = scrape_env(scrape, event="schedule", inputs={}, repository=repository, dashboard_url=dashboard_url)
    url, args = run_scrape_script(step_with_id(scrape, "scrape")["run"], env, tmp_path)
    assert url == expected
    assert args == ["-m", "skywatch.run", "--if-due"]


def test_scrape_step_gets_the_alert_secrets_and_no_provider_secret(scrape: dict[str, Any]) -> None:
    env = step_with_id(scrape, "scrape")["env"]
    passed = {name: value for name, value in env.items() if "secrets." in str(value)}
    assert passed == {name: f"${{{{ secrets.{name} }}}}" for name in SECRET_ENV_VARS}
    for name in (SCRAPE, CI):
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert set(re.findall(r"secrets\.(\w+)", text)) <= set(SECRET_ENV_VARS), name


def env_blocks(node: Any) -> Iterator[Mapping[str, Any]]:
    """Every `env:` mapping of a workflow, at any level."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key == "env" and isinstance(value, Mapping):
                yield value
            yield from env_blocks(value)
    elif isinstance(node, list):
        for item in node:
            yield from env_blocks(item)


def test_the_live_guard_is_left_to_the_github_hosted_runner() -> None:
    # The runner sets GITHUB_ACTIONS and RUNNER_ENVIRONMENT; the workflows set no guard variable and
    # run on GitHub-hosted runners only (§5.7).
    names = re.compile(r"\b(?:" + "|".join(GUARD_VARS) + r")\b")
    for name in (SCRAPE, CI):
        doc = load(name)
        for env in env_blocks(doc):
            assert not set(env) & set(GUARD_VARS), f"{name} sets {sorted(set(env) & set(GUARD_VARS))}"
        for _, step in steps(doc):
            assert not names.search(str(step.get("run", ""))), f"{name}: a script names a guard variable"
        assert {job["runs-on"] for job in doc["jobs"].values()} == {"ubuntu-latest"}


def _bash_bodies(doc: dict[str, Any]) -> list[str]:
    # Replace GitHub expressions so the remaining text is plain bash.
    return [re.sub(r"\$\{\{.*?\}\}", "X", s["run"]) for _, s in steps(doc) if "run" in s]


def test_run_scripts_are_valid_bash() -> None:
    for name in (SCRAPE, CI):
        for body in _bash_bodies(load(name)):
            proc = subprocess.run(["bash", "-n"], input=body, text=True, capture_output=True, check=False)
            assert proc.returncode == 0, f"{name}: bash syntax error: {proc.stderr}\n{body}"


# ---------------------------------------------------------------- scrape-and-deploy.yml, statically
def test_the_schedule_is_the_one_of_the_settings(scrape: dict[str, Any]) -> None:
    schedule = load_settings(SETTINGS_PATH, env={}).schedule  # the owner's file, not the copy of the tests
    assert scrape["on"]["schedule"] == [{"cron": schedule.cron}]


def test_workflow_dispatch_boolean_inputs(scrape: dict[str, Any]) -> None:
    inputs = scrape["on"]["workflow_dispatch"]["inputs"]
    assert {name: spec["type"] for name, spec in inputs.items()} == {"dry_run": "boolean", "send_alerts": "boolean"}
    assert {name: spec["default"] for name, spec in inputs.items()} == {"dry_run": False, "send_alerts": True}


def test_permissions_and_concurrency(scrape: dict[str, Any]) -> None:
    assert scrape["permissions"] == {"contents": "write", "pages": "write", "id-token": "write"}
    assert scrape["concurrency"] == {"group": "skywatch-scrape", "cancel-in-progress": False}


def test_scrape_job_timeouts_and_outputs(scrape: dict[str, Any]) -> None:
    job = scrape["jobs"]["scrape"]
    assert job["timeout-minutes"] == 45
    assert job["outputs"] == {
        "scrape_outcome": "${{ steps.scrape.outcome }}",
        "pages_outcome": "${{ steps.pages.outcome }}",
        "pages_artifact_name": "github-pages-${{ github.run_attempt }}",
    }
    step = step_with_id(scrape, "scrape")
    assert step["timeout-minutes"] == 30
    assert step["continue-on-error"] is True


def test_the_slowest_scrape_ends_before_the_timeout(scrape: dict[str, Any]) -> None:
    # A scrape step that its timeout ends leaves no record, so the gate would let the next hourly run scrape
    # again. The last request can start just before the time budget ends; nine minutes are for the rest: eight for
    # alert channels that all time out, one for the scoring and the export.
    kiwi = load_settings(SETTINGS_PATH, env={}).kiwi  # the owner's file, not the copy of the tests
    slowest = kiwi.time_budget_seconds + kiwi.timeout_seconds + 540
    assert slowest <= 60 * step_with_id(scrape, "scrape")["timeout-minutes"]


def test_checkout_is_the_tip_of_the_branch_with_depth_1(scrape: dict[str, Any]) -> None:
    assert step_using(scrape, "actions/checkout")["with"] == {"ref": "${{ github.ref_name }}", "fetch-depth": 1}


def test_python_312_with_pip_cache(scrape: dict[str, Any]) -> None:
    python = step_using(scrape, "actions/setup-python")["with"]
    assert python == {"python-version": "3.12", "cache": "pip", "cache-dependency-path": "requirements.txt"}


def test_commit_step_commits_data_and_bundles_only_when_changed(scrape: dict[str, Any]) -> None:
    script = step_named(scrape, "commit")["run"]
    assert 'git config user.name "github-actions[bot]"' in script
    assert "git add -A -- data web/public/data" in script
    assert "git diff --cached --quiet" in script, "commit only if changed"
    assert "[skip ci]" in script
    assert "git pull --rebase" in script
    assert "git push" in script and "for attempt in 1 2 3 4 5" in script, "push needs five attempts"


def test_fail_step_reports_and_fails(scrape: dict[str, Any]) -> None:
    lines = [line.strip() for line in step_named(scrape, "fail the job")["run"].strip().splitlines()]
    assert lines[0].startswith('echo "::error::')
    assert lines[-1] == "exit 1"


def test_node_24_build(scrape: dict[str, Any]) -> None:
    node = step_using(scrape, "actions/setup-node")["with"]
    assert node == {"node-version": 24, "cache": "npm", "cache-dependency-path": "web/package-lock.json"}
    assert step_running(scrape, "npm ci")["working-directory"] == "web"
    assert step_running(scrape, "npm run build")["working-directory"] == "web"


def test_node_20_comment_present() -> None:
    for name in (SCRAPE, CI):
        text = (WORKFLOWS / name).read_text(encoding="utf-8")
        assert re.search(r"#.*Node 20.*end-of-life", text), f"{name}: explain why Node 24, not 20"
        assert not re.search(r"node-version:\s*['\"]?20", text)


def test_pages_actions(scrape: dict[str, Any]) -> None:
    upload = step_with_id(scrape, "pages")
    assert upload["uses"] == "actions/upload-pages-artifact@v5"
    # One name per attempt: deploy-pages stops when a run holds two artifacts of one name, which is what a
    # re-run would leave. The deploy job takes the name from the scrape job, because "Re-run failed jobs"
    # can repeat the deploy job alone, and the artifact is then the one of an earlier attempt.
    name = "github-pages-${{ github.run_attempt }}"
    assert upload["with"] == {"name": name, "path": "web/dist"}
    assert scrape["jobs"]["scrape"]["outputs"]["pages_artifact_name"] == name
    deploy = scrape["jobs"]["deploy"]
    assert deploy["steps"][0]["with"] == {"artifact_name": "${{ needs.scrape.outputs.pages_artifact_name }}"}
    assert deploy["needs"] == "scrape"
    assert deploy["timeout-minutes"] == 10
    assert deploy["environment"]["name"] == "github-pages"
    assert [s["uses"] for s in deploy["steps"]] == ["actions/deploy-pages@v5"]


def test_current_action_majors() -> None:
    expected = {"actions/checkout": "v7", "actions/setup-python": "v7", "actions/setup-node": "v7"}
    for name in (SCRAPE, CI):
        for ref in uses(load(name)):
            action, _, version = ref.partition("@")
            if action in expected:
                assert version == expected[action], f"{name}: {ref}"


# ---------------------------------------------------------------- ci.yml
def test_ci_triggers(ci: dict[str, Any]) -> None:
    on = ci["on"]
    assert "push" in on and "pull_request" in on
    assert on["push"]["branches"] == ["main"]
    assert ci["permissions"] == {"contents": "read"}


def test_ci_needs_no_secret() -> None:
    assert "secrets." not in (WORKFLOWS / CI).read_text(encoding="utf-8")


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


# ---------------------------------------------------------------- the guides
def test_setup_names_the_workflow_its_inputs_and_every_secret(scrape: dict[str, Any]) -> None:
    guide = (ROOT / "SETUP.md").read_text(encoding="utf-8")
    names = [scrape["name"], step_with_id(scrape, "scrape")["name"], *scrape["on"]["workflow_dispatch"]["inputs"]]
    assert [name for name in (*names, *SECRET_ENV_VARS) if name not in guide] == []


def test_env_example_lists_what_an_owner_can_set_without_a_value() -> None:
    names = re.findall(r"^(\w+)=$", (ROOT / ".env.example").read_text(encoding="utf-8"), flags=re.MULTILINE)
    assert sorted(names) == sorted((*SECRET_ENV_VARS, "SKYWATCH_ALLOW_LIVE", "SKYWATCH_DASHBOARD_URL"))
