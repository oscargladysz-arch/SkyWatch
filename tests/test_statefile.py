"""The envelope of the state files and the guards that keep made-up data out of the live history
(ARCHITECTURE.md §6.1, §6.2, §11)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from skywatch import paths
from skywatch.history import statefile
from skywatch.history.statefile import StateFileError, StateModeError, check_data_dir, load_state_doc, save_state_doc
from tests.fixtures.core import NOW

LATER = NOW + timedelta(hours=7)
PAYLOAD = {"window": 180, "trips": {"b": {"z": [2, 1], "a": None}, "a": "Côte"}}
TEXT = """{
"mode":"live",
"schema_version":2,
"trips":{
"a":"Côte",
"b":{"a":null,"z":[2,1]}
},
"updated_at":"2027-01-20T16:17:12Z",
"window":180
}
"""


def _save(path: Path, payload: dict[str, Any] = PAYLOAD, mode: Any = "live", now: datetime = NOW) -> bool:
    return save_state_doc(path, payload, mode=mode, now=now, expand_keys=("trips",))


# ---- writing --------------------------------------------------------------------------------------


def test_a_file_is_the_payload_in_an_envelope_with_one_line_per_entry(tmp_path: Path) -> None:
    path = tmp_path / "state" / "x.json"
    assert _save(path) is True
    assert path.read_bytes() == TEXT.encode()
    envelope = {"mode": "live", "schema_version": 2, "updated_at": "2027-01-20T16:17:12Z"}
    assert load_state_doc(path, mode="live") == {**PAYLOAD, **envelope}
    assert list(path.parent.iterdir()) == [path]


def test_a_file_is_readable_for_everyone(tmp_path: Path) -> None:
    _save(tmp_path / "state.json")
    assert (tmp_path / "state.json").stat().st_mode & 0o777 == 0o644  # GitHub Pages refuses a site with other files


def test_the_time_moves_only_with_the_content(tmp_path: Path) -> None:
    path = tmp_path / "x.json"
    _save(path)
    assert _save(path, dict(reversed(PAYLOAD.items())), now=LATER) is False
    assert path.read_bytes() == TEXT.encode()
    assert _save(path, {**PAYLOAD, "window": 90}, now=LATER) is True
    assert json.loads(path.read_text(encoding="utf-8"))["updated_at"] == "2027-01-20T23:17:12Z"


def test_the_envelope_is_not_taken_from_the_payload(tmp_path: Path) -> None:
    path = tmp_path / "x.json"
    _save(path, {**PAYLOAD, "mode": "demo", "schema_version": 1, "updated_at": "2020-01-01T00:00:00Z"})
    assert path.read_bytes() == TEXT.encode()
    loaded = load_state_doc(path, mode="live")
    assert loaded is not None
    assert _save(path, loaded, now=LATER) is False


@pytest.mark.parametrize("before", [json.dumps(json.loads(TEXT), indent=2), "", "{", "[]", "null", '{"updated_at":7}'])
def test_a_file_in_another_form_is_written_again(tmp_path: Path, before: str) -> None:
    path = tmp_path / "x.json"
    path.write_text(before, encoding="utf-8")
    assert _save(path) is True
    assert path.read_bytes() == TEXT.encode()


@pytest.mark.parametrize("value", [float("nan"), "\ud800"])  # JSON cannot hold the one, UTF-8 not the other
def test_a_save_that_fails_leaves_the_old_file_alone(tmp_path: Path, value: Any) -> None:
    path = tmp_path / "x.json"
    _save(path)
    with pytest.raises(ValueError):
        _save(path, {"trips": {"a": value}}, now=LATER)
    assert path.read_bytes() == TEXT.encode()
    assert list(tmp_path.iterdir()) == [path]


# ---- reading --------------------------------------------------------------------------------------


def test_a_missing_file_is_no_document(tmp_path: Path) -> None:
    assert load_state_doc(tmp_path / "x.json", mode="live") is None
    assert list(tmp_path.iterdir()) == []


_NO_JSON = (b"", b"{", TEXT.encode()[:-3], TEXT.encode("latin-1"), b"<<<<<<< HEAD\n" + TEXT.encode())


@pytest.mark.parametrize("content", [*_NO_JSON, b"null", b"[]", b'"live"', b"7"])
def test_a_file_that_holds_no_json_object_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "x.json"
    path.write_bytes(content)
    with pytest.raises(StateFileError, match="x.json") as caught:
        load_state_doc(path, mode="live")
    assert caught.type is StateFileError


def _write(path: Path, **changes: Any) -> None:
    """TEXT with other values; None takes the key away."""
    doc = {**json.loads(TEXT), **changes}
    path.write_text(json.dumps({key: value for key, value in doc.items() if value is not None}), encoding="utf-8")


@pytest.mark.parametrize("run_mode", ["live", "mock", "demo"])
def test_a_run_loads_only_a_file_of_its_own_mode(tmp_path: Path, run_mode: Any) -> None:
    path = tmp_path / "x.json"
    _write(path, mode=run_mode)
    doc = load_state_doc(path, mode=run_mode)
    assert doc is not None and doc["trips"] == PAYLOAD["trips"]
    for file_mode in ("live", "mock", "demo", "dry_run", None):
        if file_mode != run_mode:
            _write(path, mode=file_mode)
            with pytest.raises(StateModeError, match="x.json"):
                load_state_doc(path, mode=run_mode)


@pytest.mark.parametrize("version", [1, 3, "2", None])
def test_another_schema_version_is_refused(tmp_path: Path, version: Any) -> None:
    path = tmp_path / "x.json"
    _write(path, schema_version=version)
    with pytest.raises(StateFileError, match="x.json.*schema_version") as caught:
        load_state_doc(path, mode="live")
    assert caught.type is StateFileError


# ---- the live folder ------------------------------------------------------------------------------


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A live folder of this test, `data`, with the folder for made-up data in it and a link to it beside it."""
    data = tmp_path / "data"
    (data / "demo").mkdir(parents=True)
    (tmp_path / "link").symlink_to(data, target_is_directory=True)
    for module in (paths, statefile):
        monkeypatch.setattr(module, "DATA_DIR", data)
        monkeypatch.setattr(module, "DEMO_DATA_DIR", data / "demo")
    return data


@pytest.mark.parametrize("mode", ["mock", "demo"])
@pytest.mark.parametrize("folder", ["data", "data/state", "data/demo-2", "data/demo/..", "data/demo/../state", "link"])
def test_made_up_data_stays_out_of_the_live_folder(tmp_path: Path, live: Path, folder: str, mode: Any) -> None:
    with pytest.raises(StateModeError):
        check_data_dir(tmp_path / folder, mode)
    with pytest.raises(StateModeError):
        _save(tmp_path / folder / "x.json", mode=mode)
    assert [path for path in live.rglob("*") if path.is_file()] == []


@pytest.mark.parametrize(
    ("folder", "mode"),
    [("data", "live"), ("data/state", "live"), ("data/demo", "demo"), ("data/demo/a/b", "mock"), ("data-2", "demo")],
)
def test_a_run_writes_into_its_own_folder(tmp_path: Path, live: Path, folder: str, mode: Any) -> None:
    check_data_dir(tmp_path / folder, mode)
    assert _save(tmp_path / folder / "x.json", mode=mode) is True
    assert load_state_doc(tmp_path / folder / "x.json", mode=mode) is not None
