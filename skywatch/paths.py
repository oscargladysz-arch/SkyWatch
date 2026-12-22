"""Canonical file paths (ARCHITECTURE.md §1, §6). Import these, never hard-code paths."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CONFIG_DIR = ROOT / "config"
SETTINGS_PATH = CONFIG_DIR / "settings.yaml"
NATIONS_MASTER_PATH = CONFIG_DIR / "nations_master.json"  # the nations, in the order of the registry
ORIGINS_PATH = CONFIG_DIR / "origins.json"  # the home airports
CITY_SELECTION_PATH = CONFIG_DIR / "city_selection.json"  # curated input to build_catalog.py
TARGETS_PATH = CONFIG_DIR / "targets.json"  # generated registry (runtime input)
REFERENCE_DIR = CONFIG_DIR / "reference"  # committed reference subset (offline fallback of scripts/build_catalog.py)

SCHEMAS_DIR = ROOT / "schemas"

DATA_DIR = ROOT / "data"  # LIVE state (committed by CI)
DEMO_DATA_DIR = DATA_DIR / "demo"  # demo/mock state (gitignored, never live)
WEB_DATA_DIR = ROOT / "web" / "public" / "data"  # exported static bundles


@dataclass(frozen=True, slots=True)
class StatePaths:
    """State files under one data root (live: data/, demo/mock: data/demo/)."""

    root: Path

    @property
    def offers(self) -> Path:
        return self.root / "state" / "offers.json"

    @property
    def baselines(self) -> Path:
        return self.root / "history" / "trip_baselines.json"

    @property
    def alerts_ledger(self) -> Path:
        return self.root / "alerts_sent.json"

    @property
    def telemetry(self) -> Path:
        return self.root / "telemetry.json"

    def all(self) -> list[Path]:
        return [self.offers, self.baselines, self.alerts_ledger, self.telemetry]


def state_paths(data_dir: Path | str = DATA_DIR) -> StatePaths:
    return StatePaths(Path(data_dir))


def is_live_data_dir(data_dir: Path | str) -> bool:
    """True for data/ itself and for every directory inside it that is not inside data/demo/.

    CI commits that tree, so non-live modes must never use it. The path is resolved first (symlinks, "..").
    """
    resolved = Path(data_dir).resolve()
    return resolved.is_relative_to(DATA_DIR.resolve()) and not resolved.is_relative_to(DEMO_DATA_DIR.resolve())


@dataclass(frozen=True, slots=True)
class WebPaths:
    """Static bundle files consumed by the frontend (ARCHITECTURE.md §9)."""

    root: Path

    @property
    def summary(self) -> Path:
        return self.root / "summary.json"

    @property
    def telemetry(self) -> Path:
        return self.root / "telemetry.json"

    @property
    def nations_dir(self) -> Path:
        return self.root / "nations"

    def nation(self, iso2: str) -> Path:
        return self.nations_dir / f"{iso2.upper()}.json"


def web_paths(out_dir: Path | str = WEB_DATA_DIR) -> WebPaths:
    return WebPaths(Path(out_dir))
