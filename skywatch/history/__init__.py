"""Persistent history: daily-lowest baselines and current-fare snapshots (ARCHITECTURE.md §6, §7.1-7.2)."""

from .baselines import BaselineStore, load_baselines, save_baselines
from .snapshots import (
    SnapshotMerge,
    Snapshots,
    best_fresh_fares,
    is_carry_forward_valid,
    load_snapshots,
    merge_snapshots,
    save_snapshots,
)
from .statefile import StateFileError, StateModeError, check_data_dir, load_state_doc, save_state_doc

__all__ = [
    "BaselineStore",
    "SnapshotMerge",
    "Snapshots",
    "StateFileError",
    "StateModeError",
    "best_fresh_fares",
    "check_data_dir",
    "is_carry_forward_valid",
    "load_baselines",
    "load_snapshots",
    "load_state_doc",
    "merge_snapshots",
    "save_baselines",
    "save_snapshots",
    "save_state_doc",
]
