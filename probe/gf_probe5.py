"""Temporary probe v5: which request shapes does GetCalendarGraph accept?

A dozen single requests, 6 s apart, from one runner: trip-length ranges, long date ranges,
multi-airport cities, per-direction travel-time caps and the booking horizon. Same honest client
as v4 (self-identifying User-Agent, no cookies, no retries); stops at the first refusal that is
not a plain "bad request" answer. Always exits 0 and prints one JSON object.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import sys
import time
import urllib.parse

import httpx

from gf_probe4 import CTYPE, FATAL, HOST, ORIGINS, QUERY, RPC_PATH, UA, hard_signal, rpc_outcome, seg


def body(dests, d_from, d_to, n_min, n_max, cap_out=None, cap_back=None, origins=ORIGINS) -> str:
    ret = (dt.date.fromisoformat(d_from) + dt.timedelta(days=n_min)).isoformat()
    segs = [seg(origins, dests, d_from, cap_out), seg(dests, origins, ret, cap_back)]
    settings = [None, None, 1, None, [], 1, [1, 0, 0, 0], None, None, None, None, None, None, segs,
                None, None, None, 1]
    inner = [None, settings, [d_from, d_to], None, [n_min, n_max]]
    outer = json.dumps([None, json.dumps(inner, separators=(",", ":"))], separators=(",", ":"))
    return "f.req=" + urllib.parse.quote(outer, safe="")


CASES = [
    ("control_7n", body(["KEF"], "2027-05-17", "2027-07-09", 7, 7)),
    ("nights_7_to_9", body(["KEF"], "2027-05-17", "2027-07-09", 7, 9)),
    ("nights_10_to_13", body(["AMS"], "2027-05-17", "2027-07-03", 10, 13)),
    ("range_175_days", body(["KEF"], "2027-01-07", "2027-06-30", 3, 3)),
    ("city_two_airports", body(["NRT", "HND"], "2027-05-17", "2027-07-06", 10, 10)),
    ("lw_cap_360_405", body(["KEF"], "2027-01-14", "2027-03-14", 3, 3, 360, 405)),
    ("lw_cap_360_360", body(["KEF"], "2027-01-14", "2027-03-14", 3, 3, 360, 360)),
    ("b8_cap_600_645", body(["GRU"], "2027-05-17", "2027-07-09", 7, 7, 600, 645)),
    ("horizon_300_days", body(["KEF"], "2027-10-01", "2027-11-29", 3, 3)),
    ("single_date", body(["DEL"], "2027-03-04", "2027-03-04", 10, 10)),
    ("spring_7_to_10", body(["LIM"], "2027-03-04", "2027-03-07", 7, 10)),
    ("tiny_airport", body(["FUN"], "2027-05-17", "2027-07-06", 10, 10)),
]


def detail(text: str) -> dict:
    """Row-level summary: trip lengths seen, date span, a few sample rows."""
    t = text.lstrip()
    if t.startswith(")]}'"):
        t = t[4:]
    dec, i, rows = json.JSONDecoder(), 0, []
    while i < len(t):
        while i < len(t) and t[i] in "0123456789 \t\r\n":
            i += 1
        if i >= len(t):
            break
        try:
            outer, i = dec.raw_decode(t, i)
        except ValueError:
            break
        for row in outer if isinstance(outer, list) else []:
            if isinstance(row, list) and row and row[0] == "wrb.fr" and len(row) > 2 and isinstance(row[2], str):
                try:
                    payload = json.loads(row[2])
                except ValueError:
                    continue
                for it in (payload[-1] if isinstance(payload, list) and payload else None) or []:
                    if isinstance(it, list) and len(it) >= 2 and isinstance(it[0], str) and isinstance(it[1], str):
                        try:
                            price = it[2][0][1]
                        except (TypeError, IndexError):
                            price = None
                        rows.append((it[0], it[1], price))
    if not rows:
        return {}
    lengths = collections.Counter(
        (dt.date.fromisoformat(r) - dt.date.fromisoformat(d)).days for d, r, _ in rows)
    priced = sorted((p, d, r) for d, r, p in rows if isinstance(p, (int, float)) and p > 0)
    departs = sorted({d for d, _, _ in rows})
    return {
        "rows": len(rows),
        "departs": len(departs),
        "first": departs[0],
        "last": departs[-1],
        "lengths": dict(sorted(lengths.items())),
        "cheapest": [[d, r, p] for p, d, r in priced[:3]],
    }


def main() -> dict:
    out: dict = {"probe": "gf5", "ua": UA,
                 "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "cases": []}
    t0 = time.monotonic()
    with httpx.Client(follow_redirects=False, timeout=90.0, headers={"user-agent": UA}) as client:
        for n, (name, payload) in enumerate(CASES):
            if n:
                time.sleep(6)
            rec: dict = {"case": name, "t": round(time.monotonic() - t0)}
            t1 = time.monotonic()
            try:
                r = client.post(HOST + RPC_PATH + QUERY, content=payload, headers={"content-type": CTYPE})
            except Exception as exc:  # noqa: BLE001
                rec["err"] = type(exc).__name__
                out["cases"].append(rec)
                continue
            text = r.text
            outcome = rpc_outcome(text) if r.status_code == 200 else {}
            rec.update({"s": r.status_code, "b": len(text), "ms": round((time.monotonic() - t1) * 1000)})
            rec.update(outcome)
            rec.update(detail(text))
            signal = hard_signal(r.status_code, r.headers.get("location"), text, outcome, 0)
            if signal:
                rec["sig"] = signal
            out["cases"].append(rec)
            # error 3 = "invalid argument" answers a malformed request and is not a refusal
            if signal in FATAL or (signal and outcome.get("c") != 3):
                out["stopped_by"] = signal
                break
    return out


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:  # noqa: BLE001
        result = {"probe": "gf5", "crash": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
