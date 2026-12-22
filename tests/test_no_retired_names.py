"""No retired name is left in the tree (ARCHITECTURE.md §14).

A retired name belongs to a fare source, a file, a class or a field that SkyWatch does not have. Code that holds one
is dead or broken, and a text that holds one is wrong. The names are chosen so that none of them turns up by accident:
a plain word such as "route" is not in the list, because the setting `cooldown_scope: route` is in use.

Not read are config/ apart from the settings (its lists of cities and airports come from Travelpayouts), what a run or
a build writes, and the two test files that need the names.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from skywatch.paths import ROOT

SCANNED_DIRS = (".github", "schemas", "scripts", "skywatch", "tests", "web/scripts", "web/src")
SCANNED_FILES = (
    ".env.example",
    ".gitignore",
    "ARCHITECTURE.md",
    "Makefile",
    "README.md",
    "SETUP.md",
    "config/settings.yaml",
    "pyproject.toml",
    "web/index.html",
    "web/package.json",
    "web/vite.config.ts",
)
SCANNED_SUFFIXES = frozenset(
    {".css", ".html", ".json", ".md", ".mjs", ".py", ".toml", ".ts", ".tsx", ".txt", ".yaml", ".yml"}
)
NOT_SCANNED = frozenset(
    {
        "tests/test_config.py",  # checks that a settings file with a retired key is refused
        "tests/test_no_retired_names.py",
    }
)

TOKENS_ANY_CASE = ("travelpayouts", "serpapi", "aviasales")
TOKENS = (
    "MOCK_TP_TOKEN",
    "TripWindow",
    "RouteStatus",
    "RouteCheck",
    "ScoredRoute",
    "RouteScan",
    "ScanState",
    "RoutePlan",
    "FlexSettings",
    "enabled_windows",
    "include_flex",
    "require_verified",
    "weekday_match",
    "gapfill",
    "airport_routes",
    "by_origin",
    "best_origin",
    "route_ref",
    "scan_state",
    "snapshots.json",
    "route_baselines",
    "history.snapshots",
    "google_calendar",
    "GoogleCalendar",
    "price_calendar",
    "PriceCalendar",
    "search_nights",
    "source_horizon",
    "pair_budget",
    "refusal_streak",
    "window_closed",
    "never_looked_up",
    "typical_price",
    "options_priced",
    "separate_tickets",
    "run_hour",
    "trips_updated",
    "fares_found",
    "route_key",
    "iter_routes",
)
#: Not looked for in web/, where "flex" is a CSS class.
QUOTED_TOKENS = ('"strict"', "'strict'", '"flex"', "'flex'")

#: The files in which a retired name is right.
ALLOWED = {
    "ARCHITECTURE.md": {"travelpayouts"},  # §4: where the lists of cities and airports come from
    "SETUP.md": {"travelpayouts", "serpapi"},  # §10: the secrets that an upgrade deletes
    "scripts/build_catalog.py": {"travelpayouts"},  # downloads those lists
    "tests/test_catalog_build.py": {"travelpayouts"},
}


def scanned_files(root: Path) -> list[Path]:
    """The files the test reads, in a stable order. A listed file or directory that is missing is an error."""
    found = [root / name for name in SCANNED_FILES]
    for name in SCANNED_DIRS:
        base = root / name
        assert base.is_dir(), f"{name}/ is missing"
        found += [
            path
            for path in base.rglob("*")
            if path.is_file()
            and path.suffix in SCANNED_SUFFIXES
            and "__pycache__" not in path.parts
            and path.relative_to(root).as_posix() not in NOT_SCANNED
        ]
    return sorted(found, key=lambda path: path.relative_to(root).as_posix())


def retired_names(root: Path, path: Path) -> list[tuple[int, str]]:
    """(line number, name) for every retired name in the file; line 0 is the name of the file itself."""
    rel = path.relative_to(root).as_posix()
    tokens = TOKENS if rel.startswith("web/") else TOKENS + QUOTED_TOKENS
    hits: list[tuple[int, str]] = []
    for number, line in enumerate([path.name, *path.read_text(encoding="utf-8").splitlines()]):
        lowered = line.lower()
        hits += [(number, token) for token in TOKENS_ANY_CASE if token in lowered]
        hits += [(number, token) for token in tokens if token in line]
    return [(number, token) for number, token in hits if token not in ALLOWED.get(rel, ())]


def write(root: Path, name: str, text: str = "x\n") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_no_retired_name_is_left() -> None:
    hits = [
        f"{path.relative_to(ROOT).as_posix()}:{number}: {token}"
        for path in scanned_files(ROOT)
        for number, token in retired_names(ROOT, path)
    ]
    assert not hits, f"{len(hits)} retired names:\n" + "\n".join(hits)


def test_the_scan_reads_code_tests_web_and_documents(tmp_path: Path) -> None:
    read = {
        ".github/workflows/ci.yml",
        "schemas/summary.schema.json",
        "scripts/build_catalog.py",
        "skywatch/ingest/plan.py",
        "tests/fixtures/kiwi/README.md",
        "tests/test_cli.py",
        "web/scripts/make-sample-data.mjs",
        "web/src/App.tsx",
        "web/src/index.css",
        *SCANNED_FILES,
    }
    skipped = {
        "config/origins.json",
        "data/state/offers.json",
        "skywatch/__pycache__/stale.json",
        "skywatch/__pycache__/serpapi.cpython-312.pyc",
        "tests/test_config.py",
        "tests/test_no_retired_names.py",
        "web/node_modules/package/index.ts",
        "web/public/data/summary.json",
    }
    for name in read | skipped:
        write(tmp_path, name)

    assert [path.relative_to(tmp_path).as_posix() for path in scanned_files(tmp_path)] == sorted(read)


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("skywatch/x.py", 'URL = "https://api.TravelPayouts.com"\n# SerpApi', [(1, "travelpayouts"), (2, "serpapi")]),
        ("skywatch/x.py", "class TripWindow: ...\ntripwindow = 1", [(1, "TripWindow")]),
        ("skywatch/x.py", "window = \"strict\"\nnights = {'flex': 7}\nstrictly = 1", [(1, '"strict"'), (2, "'flex'")]),
        ("skywatch/x.py", "from .history.snapshots import route_key", [(1, "history.snapshots"), (1, "route_key")]),
        ("tests/fixtures/price_calendar.json", "{}", [(0, "price_calendar")]),
        ("web/src/x.tsx", '<p className="flex">{trip.typical_price}</p>', [(1, "typical_price")]),
        ("README.md", "Delete `SERPAPI_KEY`.", [(1, "serpapi")]),
        ("SETUP.md", "Delete `SERPAPI_KEY`.\nThe section `google_calendar`", [(2, "google_calendar")]),
    ],
)
def test_what_counts_as_a_retired_name(tmp_path: Path, name: str, text: str, expected: list[tuple[int, str]]) -> None:
    assert retired_names(tmp_path, write(tmp_path, name, text)) == expected
