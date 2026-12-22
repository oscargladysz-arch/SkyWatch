"""Deterministic, git-friendly JSON I/O (ARCHITECTURE.md §6.1).

Rules: sorted keys, compact separators, UTF-8 (ensure_ascii=False), no NaN/Infinity,
trailing newline, atomic replace, and write-only-if-changed so unchanged files never churn git.
Large maps can be written "one entry per line" so diffs and delta compression stay small.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

_SEP = (",", ":")


def dumps_compact(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=_SEP, allow_nan=False)


def dumps_deterministic(obj: Any, *, expand_keys: tuple[str, ...] = ()) -> str:
    """Serialize deterministically.

    Top-level dicts are written one key per line. For each top-level key named in
    `expand_keys` whose value is a dict or list, every entry is written on its own line.
    Output always ends with a newline.
    """
    if not isinstance(obj, dict):
        return dumps_compact(obj) + "\n"
    lines = ["{"]
    keys = sorted(obj)
    for i, key in enumerate(keys):
        value = obj[key]
        comma = "," if i < len(keys) - 1 else ""
        k = json.dumps(key, ensure_ascii=False)
        if key in expand_keys and isinstance(value, dict) and value:
            lines.append(f"{k}:{{")
            sub = sorted(value)
            for j, sk in enumerate(sub):
                sc = "," if j < len(sub) - 1 else ""
                lines.append(f"{json.dumps(sk, ensure_ascii=False)}:{dumps_compact(value[sk])}{sc}")
            lines.append("}" + comma)
        elif key in expand_keys and isinstance(value, list) and value:
            lines.append(f"{k}:[")
            for j, item in enumerate(value):
                sc = "," if j < len(value) - 1 else ""
                lines.append(dumps_compact(item) + sc)
            lines.append("]" + comma)
        else:
            lines.append(f"{k}:{dumps_compact(value)}{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def write_text_if_changed(path: Path | str, text: str) -> bool:
    """Atomically write `text` to `path` unless identical. Returns True if the file changed."""
    p = Path(path)
    if p.exists():
        try:
            if p.read_text(encoding="utf-8") == text:
                return False
        except (OSError, ValueError):  # unreadable, or no UTF-8 text: write it again
            pass
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        # mkstemp creates 0600 files; published data must be world-readable (GitHub Pages artifacts).
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True


def write_json(path: Path | str, obj: Any, *, expand_keys: tuple[str, ...] = ()) -> bool:
    """Deterministically write JSON. Returns True if the file content changed."""
    return write_text_if_changed(path, dumps_deterministic(obj, expand_keys=expand_keys))


def read_json(path: Path | str, default: Any = None) -> Any:
    """Read JSON; return `default` if the file does not exist. Invalid JSON raises."""
    p = Path(path)
    if not p.exists():
        return default
    with p.open("r", encoding="utf-8") as fh:
        return json.load(fh)
