"""Git-safe state files with the demo-pollution guards (ARCHITECTURE.md §6.1, §6.2, §11).

Every state file written here is deterministic JSON carrying ``schema_version``, ``mode`` and ``updated_at``.

Guards:
* A run only loads state files whose ``mode`` equals the run's mode. In particular a **live** run
  refuses any file whose mode is not ``"live"`` (a demo/mock file can never pollute live history).
* A non-live run refuses to read or write the live ``data/`` directory (``paths.is_live_data_dir``).

``updated_at`` only changes when the rest of the document changes, so write-only-if-changed holds.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from ..jsonio import dumps_deterministic, read_json, write_json
from ..models import BundleMode
from ..paths import DATA_DIR, DEMO_DATA_DIR, is_live_data_dir
from ..timeutil import iso_utc

STATE_SCHEMA_VERSION = 2
_ENVELOPE_KEYS = ("schema_version", "mode", "updated_at")


class StateFileError(RuntimeError):
    """A state file is unreadable or has an unsupported shape/version."""


class StateModeError(StateFileError):
    """Refused to mix state between modes (the demo-pollution guard)."""


def check_data_dir(data_dir: Path | str, mode: BundleMode) -> None:
    """Raise unless ``mode`` may use ``data_dir`` (non-live modes must never touch the live dir)."""
    if mode != "live" and is_live_data_dir(data_dir):
        raise StateModeError(
            f"refusing to use the live data dir {Path(data_dir)} in {mode!r} mode; "
            f"use a directory under {DEMO_DATA_DIR} instead"
        )


def _is_live_state_path(path: Path) -> bool:
    """True when ``path`` lives in the live ``data/`` tree (but not under ``data/demo/``)."""
    p = path.resolve()
    if not p.is_relative_to(DATA_DIR.resolve()):
        return False
    return not p.is_relative_to(DEMO_DATA_DIR.resolve())


def load_state_doc(path: Path | str, *, mode: BundleMode) -> dict[str, Any] | None:
    """Load a state document, or None when the file does not exist.

    Raises ``StateModeError`` when the file's ``mode`` differs from ``mode`` and
    ``StateFileError`` when it is not a JSON object or its ``schema_version`` is not ``STATE_SCHEMA_VERSION``.
    """
    p = Path(path)
    if not p.exists():
        return None
    try:
        doc = read_json(p)
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        raise StateFileError(f"{p} is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise StateFileError(f"{p} must contain a JSON object")
    file_mode = doc.get("mode")
    if file_mode != mode:
        raise StateModeError(
            f"{p} has mode={file_mode!r}; a {mode!r} run refuses to load it (demo-pollution guard)"
        )
    if doc.get("schema_version") != STATE_SCHEMA_VERSION:
        raise StateFileError(f"{p} has unsupported schema_version={doc.get('schema_version')!r}")
    return doc


def save_state_doc(
    path: Path | str,
    payload: Mapping[str, Any],
    *,
    mode: BundleMode,
    now: datetime,
    expand_keys: tuple[str, ...] = (),
) -> bool:
    """Write ``payload`` wrapped in the state envelope. Returns True if the file changed.

    ``updated_at`` is only refreshed when the payload (or mode) actually changed.
    """
    p = Path(path)
    if mode != "live" and _is_live_state_path(p):
        raise StateModeError(f"refusing to write {mode!r} state into the live data dir ({p})")
    doc: dict[str, Any] = {k: v for k, v in payload.items() if k not in _ENVELOPE_KEYS}
    doc["schema_version"] = STATE_SCHEMA_VERSION
    doc["mode"] = mode
    previous_stamp = _existing_stamp_if_unchanged(p, doc, expand_keys)
    if previous_stamp is not None:
        return False
    doc["updated_at"] = iso_utc(now)
    return write_json(p, doc, expand_keys=expand_keys)


def _existing_stamp_if_unchanged(path: Path, doc: dict[str, Any], expand_keys: tuple[str, ...]) -> str | None:
    """The file's current ``updated_at`` if re-serializing ``doc`` with it reproduces the file byte-for-byte."""
    try:
        text = path.read_text(encoding="utf-8")
        existing = json.loads(text)
    except (OSError, ValueError):
        return None
    stamp = existing.get("updated_at") if isinstance(existing, dict) else None
    if not isinstance(stamp, str):
        return None
    if dumps_deterministic({**doc, "updated_at": stamp}, expand_keys=expand_keys) == text:
        return stamp
    return None
