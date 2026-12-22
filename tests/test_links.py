"""Links to Google Flights and to the dashboard, the home point of the map and the file paths (ARCHITECTURE.md §6.2,
§7.2, §9): `links.py`, `geo.py` and `paths.py` share this test file.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from skywatch.engine import derive_trip
from skywatch.geo import mean_point
from skywatch.links import GOOGLE_FLIGHTS_BASE, dashboard_nation_link, google_flights_link, tfs_param
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR, ROOT, is_live_data_dir, state_paths, web_paths
from tests.fixtures.core import NOW, RUN_AT, make_ctx, make_offer, make_settings, make_store, make_trip

ORIGINS = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA")

# The six origins to KEF, 2027-03-11 to 2027-03-21.
GOLDEN_TFS = (
    "CBwQAhpLEgoyMDI3LTAzLTExagcIARIDRVdSagcIARIDSkZLagcIARIDUEhMagcIARIDSUFEagcIARIDQldJagcIARIDRENBcgcIARIDS0VG"
    "GksSCjIwMjctMDMtMjFqBwgBEgNLRUZyBwgBEgNFV1JyBwgBEgNKRktyBwgBEgNQSExyBwgBEgNJQURyBwgBEgNCV0lyBwgBEgNEQ0FAAUgB"
    "cAGYAQE"
)


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = buf[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, i


def _fields(buf: bytes) -> list[tuple[int, int | bytes]]:
    """One protobuf message as (field, value) pairs: an int for a varint, bytes for a length-delimited field."""
    out: list[tuple[int, int | bytes]] = []
    i = 0
    while i < len(buf):
        tag, i = _varint(buf, i)
        field, wire_type = tag >> 3, tag & 7
        if wire_type == 0:
            value, i = _varint(buf, i)
            out.append((field, value))
        else:
            assert wire_type == 2
            size, i = _varint(buf, i)
            assert i + size <= len(buf)
            out.append((field, buf[i : i + size]))
            i += size
    return out


def _segment(raw: int | bytes) -> tuple[str, list[str], list[str]]:
    """(date, departure airports, arrival airports) of one segment of the message."""
    assert isinstance(raw, bytes)
    day, frm, to = "", [], []
    for field, value in _fields(raw):
        assert isinstance(value, bytes)
        if field == 2:
            day = value.decode("ascii")
            continue
        assert field in (13, 14)
        airport = _fields(value)
        assert len(airport) == 2 and airport[0] == (1, 1) and airport[1][0] == 2
        code = airport[1][1]
        assert isinstance(code, bytes)
        (frm if field == 13 else to).append(code.decode("ascii"))
    return day, frm, to


def _decode(param: str) -> list[tuple[int, int | bytes]]:
    assert "=" not in param
    return _fields(base64.urlsafe_b64decode(param + "=" * (-len(param) % 4)))


def test_the_golden_tfs_value() -> None:
    assert tfs_param(ORIGINS, ("KEF",), "2027-03-11", "2027-03-21") == GOLDEN_TFS


def test_the_full_link() -> None:
    assert google_flights_link(ORIGINS, ("KEF",), "2027-03-11", "2027-03-21") == (
        f"https://www.google.com/travel/flights?tfs={GOLDEN_TFS}&hl=en&gl=us&curr=USD"
    )


def test_the_link_suffix_follows_market_and_currency() -> None:
    link = google_flights_link(ORIGINS, ("KEF",), "2027-03-11", "2027-03-21", market="gb", currency="gbp")
    assert link == f"{GOOGLE_FLIGHTS_BASE}?tfs={GOLDEN_TFS}&hl=en&gl=gb&curr=GBP"


def test_the_message_asks_both_directions_for_every_airport() -> None:
    fields = _decode(tfs_param(ORIGINS, ("HND", "NRT"), "2027-06-14", "2027-06-24"))
    assert [field for field, _ in fields] == [1, 2, 3, 3, 8, 9, 14, 19]
    assert fields[:2] == [(1, 28), (2, 2)]
    assert fields[4:] == [(8, 1), (9, 1), (14, 1), (19, 1)]
    assert _segment(fields[2][1]) == ("2027-06-14", list(ORIGINS), ["HND", "NRT"])
    assert _segment(fields[3][1]) == ("2027-06-24", ["HND", "NRT"], list(ORIGINS))


def test_a_segment_of_more_than_127_bytes_keeps_its_length() -> None:
    airports = tuple(f"A{i:02d}" for i in range(13))
    fields = _decode(tfs_param(ORIGINS, airports, "2027-06-14", "2027-06-24"))
    outbound = fields[2][1]
    assert isinstance(outbound, bytes) and len(outbound) == 183  # 12 bytes for the day, 9 for each airport
    assert _segment(outbound) == ("2027-06-14", list(ORIGINS), list(airports))
    assert _segment(fields[3][1]) == ("2027-06-24", list(airports), list(ORIGINS))


@pytest.mark.parametrize(
    ("back", "back_times", "take_off_home"),
    [
        ("2027-06-14", ("17:05", "19:10", 0), "2027-06-14"),
        ("2027-06-14", ("23:30", "01:20", 1), "2027-06-13"),  # back home on the day after the take-off
    ],
)
def test_the_link_of_a_fare_asks_for_the_days_of_its_take_offs(
    back: str, back_times: tuple[str, str, int], take_off_home: str
) -> None:
    settings = make_settings({"search": {"market": "ca"}})
    ctx = make_ctx(NOW.date(), settings)
    trip = make_trip("REK:break_11@postgrad-2027", ctx=ctx)
    offer = make_offer(510, "2027-06-01", back, origin="EWR", home="JFK", back_times=back_times)
    store = make_store((trip, RUN_AT, [offer]))
    fare = derive_trip(trip, store, settings, ctx, now=NOW, checked={trip.key}, mode="live").fare
    assert fare is not None and (fare.depart_date, fare.return_date) == ("2027-06-01", back)
    start, _, rest = fare.google_flights_link.partition("?tfs=")
    param, _, suffix = rest.partition("&")
    assert (start, suffix) == (GOOGLE_FLIGHTS_BASE, "hl=en&gl=ca&curr=USD")
    # It asks for every home airport and every airport of the city, whichever of them the fare uses.
    fields = _decode(param)
    assert _segment(fields[2][1]) == ("2027-06-01", list(ORIGINS), ["KEF", "RKV"])
    assert _segment(fields[3][1]) == (take_off_home, ["KEF", "RKV"], list(ORIGINS))


@pytest.mark.parametrize(("origins", "airports"), [((), ("KEF",)), (ORIGINS, ()), ((), ())])
def test_an_empty_list_raises(origins: tuple[str, ...], airports: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        tfs_param(origins, airports, "2027-03-11", "2027-03-21")
    with pytest.raises(ValueError):
        google_flights_link(origins, airports, "2027-03-11", "2027-03-21")


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "2027-3-11",
        "2027/03/11",
        "20270311",
        "2027-W10-4",
        "2027-02-30",
        "2027-13-01",
        "2027-03-11T00:00",
        " 2027-03-11",
        "2027-03-11\n",
    ],
)
def test_a_date_that_is_not_yyyy_mm_dd_raises(bad: str) -> None:
    with pytest.raises(ValueError):
        tfs_param(ORIGINS, ("KEF",), bad, "2027-03-21")
    with pytest.raises(ValueError):
        tfs_param(ORIGINS, ("KEF",), "2027-03-11", bad)
    with pytest.raises(ValueError):
        google_flights_link(ORIGINS, ("KEF",), bad, "2027-03-21")


def test_dashboard_nation_link() -> None:
    base = "https://example.invalid/SkyWatch/"
    assert dashboard_nation_link(base, "is") == f"{base}#nation/IS"
    assert dashboard_nation_link(base.rstrip("/"), "JP") == f"{base}#nation/JP"
    assert dashboard_nation_link(f"{base}#telemetry", "PE") == f"{base}#nation/PE"
    assert dashboard_nation_link(None, "IS") is None
    assert dashboard_nation_link("", "IS") is None


def test_mean_point_is_the_arithmetic_mean() -> None:
    assert mean_point([(0.0, 0.0), (10.0, -20.0)]) == (5.0, -10.0)
    assert mean_point([(40.6413, -73.7781)]) == (40.6413, -73.7781)
    assert mean_point(iter([(1.0, 2.0), (3.0, 4.0), (5.0, 6.0)])) == (3.0, 4.0)


def test_mean_point_does_not_depend_on_the_order() -> None:
    # Summed left to right, 0.1 + 0.2 + 0.3 and 0.3 + 0.2 + 0.1 differ in the last bit.
    assert mean_point([(0.1, 0.3), (0.2, 0.2), (0.3, 0.1)]) == mean_point([(0.3, 0.1), (0.2, 0.2), (0.1, 0.3)])


def test_the_home_point_of_the_six_origins() -> None:
    origins = [  # config/origins.json, in settings order
        (40.6895, -74.1745),
        (40.6413, -73.7781),
        (39.8744, -75.2424),
        (38.9531, -77.4565),
        (39.1774, -76.6684),
        (38.8512, -77.0402),
    ]
    lat, lon = mean_point(origins)
    assert (round(lat, 4), round(lon, 4)) == (39.6978, -75.7267)


def test_mean_point_of_no_point_raises() -> None:
    with pytest.raises(ValueError):
        mean_point([])


@pytest.mark.parametrize(
    ("data_dir", "live"),
    [
        (DATA_DIR, True),
        (DATA_DIR / "state", True),
        (DATA_DIR / "history", True),
        (DATA_DIR / "demo-old", True),
        (DEMO_DATA_DIR / ".." / "state", True),
        (DEMO_DATA_DIR, False),
        (DEMO_DATA_DIR / "mock", False),
        (DEMO_DATA_DIR / "seed", False),
        (ROOT, False),
        (ROOT / "web" / "public" / "data", False),
    ],
)
def test_is_live_data_dir(data_dir: Path, live: bool) -> None:
    assert is_live_data_dir(data_dir) is live
    assert is_live_data_dir(str(data_dir)) is live


def test_a_temporary_directory_is_not_live(tmp_path: Path) -> None:
    assert is_live_data_dir(tmp_path) is False
    assert is_live_data_dir(tmp_path / "data" / "state") is False


def test_a_relative_data_dir_is_resolved_from_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(ROOT)
    assert is_live_data_dir("data/state") is True
    assert is_live_data_dir("data/demo/mock") is False
    monkeypatch.chdir(tmp_path)
    assert is_live_data_dir("data/state") is False


def test_a_symlink_into_the_live_tree_is_live(tmp_path: Path) -> None:
    link = tmp_path / "state"
    link.symlink_to(DATA_DIR / "state", target_is_directory=True)
    assert is_live_data_dir(link) is True


def test_state_paths_are_the_four_files_of_one_root(tmp_path: Path) -> None:
    paths = state_paths(tmp_path)
    assert paths.all() == [
        tmp_path / "state" / "offers.json",
        tmp_path / "history" / "trip_baselines.json",
        tmp_path / "alerts_sent.json",
        tmp_path / "telemetry.json",
    ]
    assert paths.all() == [paths.offers, paths.baselines, paths.alerts_ledger, paths.telemetry]
    assert state_paths(str(tmp_path)) == paths
    assert state_paths().root == DATA_DIR


def test_web_paths_are_the_bundles_of_the_dashboard(tmp_path: Path) -> None:
    paths = web_paths(tmp_path)
    assert (paths.summary, paths.telemetry) == (tmp_path / "summary.json", tmp_path / "telemetry.json")
    assert paths.nation("is") == paths.nation("IS") == tmp_path / "nations" / "IS.json"
    assert web_paths(str(tmp_path)) == paths
    assert web_paths().summary == ROOT / "web" / "public" / "data" / "summary.json"
