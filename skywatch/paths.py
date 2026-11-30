"""Canonical file paths (ARCHITECTURE.md §1, §6). Import these, never hard-code paths."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CONFIG_DIR = ROOT / "config"
SETTINGS_PATH = CONFIG_DIR / "settings.yaml"
NATIONS_MASTER_PATH = CONFIG_DIR / "nations_master.json"  # frozen 167-nation list
ORIGINS_PATH = CONFIG_DIR / "origins.json"  # frozen 6 origins
CITY_SELECTION_PATH = CONFIG_DIR / "city_selection.json"  # curated input to build_catalog.py
TARGETS_PATH = CONFIG_DIR / "targets.json"  # generated registry (runtime input)
AIRLINES_PATH = CONFIG_DIR / "airlines.json"  # generated {IATA: name}
REFERENCE_DIR = CONFIG_DIR / "reference"  # committed Travelpayouts reference fallback

SCHEMAS_DIR = ROOT / "schemas"

DATA_DIR = ROOT / "data"  # LIVE state (committed by CI)
DEMO_DATA_DIR = DATA_DIR / "demo"  # demo/mock state (gitignored, never live)
WEB_DATA_DIR = ROOT / "web" / "public" / "data"  # exported static bundles


@dataclass(frozen=True, slots=True)
class StatePaths:
    """State files under one data root (live: data/, demo/mock: data/demo/)."""

    root: Path

    @property
    def baselines(self) -> Path:
        return self.root / "history" / "route_baselines.json"

    @property
    def snapshots(self) -> Path:
        return self.root / "state" / "snapshots.json"

    @property
    def scan_state(self) -> Path:
        return self.root / "state" / "scan_state.json"

    @property
    def alerts_ledger(self) -> Path:
        return self.root / "alerts_sent.json"

    @property
    def telemetry(self) -> Path:
        return self.root / "telemetry.json"

    def all(self) -> list[Path]:
        return [self.baselines, self.snapshots, self.scan_state, self.alerts_ledger, self.telemetry]


def state_paths(data_dir: Path | str = DATA_DIR) -> StatePaths:
    return StatePaths(Path(data_dir))


def is_live_data_dir(data_dir: Path | str) -> bool:
    """True when `data_dir` is the committed live state dir (non-live modes must never write there)."""
    return Path(data_dir).resolve() == DATA_DIR.resolve()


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
