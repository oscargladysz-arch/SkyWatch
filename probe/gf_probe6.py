"""Temporary probe v6: what does one polite five-minute window look like, request by request?

v4 and v5 showed that single-date lookups are answered even while multi-date lookups are refused
in bursts. This run sends one steady stream for 285 seconds (4 s after each answer, sequential,
same honest client as before) and alternates the shapes the production client would use:
single dates with and without a travel-time limit, date ranges of 4 to 56 days, a trip-length
range, and two-airport cities. A per-request refusal (long form) does not end the run, because
the point is to see the bursts come and go; a hard refusal (short form), an HTTP block, a
redirect or a bot-check page ends it at once. Always exits 0 and prints one JSON object.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import statistics
import sys
import time

import httpx

from gf_probe4 import CTYPE, FAR, FATAL, HOST, MID, NEAR, QUERY, RPC_PATH, UA, hard_signal, rpc_outcome
from gf_probe5 import body, detail

WINDOW_S = 285.0
GAP_S = 4.0
PAIRS = [["NRT", "HND"], ["EZE", "AEP"], ["GIG", "SDU"], ["PEK", "PKX"], ["ICN", "GMP"]]

sleep = time.sleep  # replaced by the offline test
clock = time.monotonic


def _far(n: int, k: int) -> list[str]:
    return [FAR[(5 * n + k) % len(FAR)]]


def _mid(n: int, k: int) -> list[str]:
    return [MID[(n + k) % len(MID)]]


def _near(n: int, k: int) -> list[str]:
    return [NEAR[(n + k) % len(NEAR)]]


# kind -> cycle index -> (destinations, first departure, last departure, nights min, nights max,
#                         outbound limit, return limit)
KINDS = {
    "p_far": lambda n: (_far(n, 0), "2027-03-04", "2027-03-04", 10, 10, None, None),
    "w51": lambda n: (_mid(n, 8), "2027-05-17", "2027-07-06", 10, 10, None, None),
    "p_lw": lambda n: (_near(n, 0), "2027-01-14", "2027-01-14", 3, 3, 360, 405),
    "w28": lambda n: (_far(n, 4), "2027-05-17", "2027-06-13", 10, 10, None, None),
    "p_b8": lambda n: (_mid(n, 0), "2027-05-18", "2027-05-18", 7, 7, 600, 645),
    "ctrl": lambda n: (["KEF"], "2027-05-17", "2027-07-06", 10, 10, None, None),
    "m2": lambda n: (PAIRS[n % len(PAIRS)], "2027-03-04", "2027-03-04", 10, 10, None, None),
    "w14": lambda n: (_far(n, 3), "2027-05-17", "2027-05-30", 10, 10, None, None),
    "p_far2": lambda n: (_far(n, 1), "2027-06-01", "2027-06-01", 10, 10, None, None),
    "w56_lwc": lambda n: (_near(n, 9), "2027-01-14", "2027-03-10", 3, 3, 360, 405),
    "r_pt": lambda n: (_mid(n, 2), "2027-03-04", "2027-03-04", 7, 10, None, None),
    "w7": lambda n: (_far(n, 2), "2027-05-17", "2027-05-23", 10, 10, None, None),
    "p_lw2": lambda n: (_near(n, 5), "2027-02-11", "2027-02-11", 3, 3, 360, 405),
    "r_7_9": lambda n: (_mid(n, 12), "2027-05-17", "2027-05-30", 7, 9, None, None),
    "w4_b8c": lambda n: (_mid(n, 4), "2027-03-04", "2027-03-07", 7, 7, 600, 645),
}
CYCLE = list(KINDS)


def plan(i: int) -> tuple[str, list[str], str]:
    kind = CYCLE[i % len(CYCLE)]
    dests, first, last, n_min, n_max, cap_out, cap_back = KINDS[kind](i // len(CYCLE))
    return kind, dests, body(dests, first, last, n_min, n_max, cap_out, cap_back)


def summarize(rows: list[dict]) -> dict:
    by: dict = collections.defaultdict(lambda: {"sent": 0, "data": 0, "empty": 0, "refused": 0, "other": 0, "ms": []})
    for r in rows:
        k = by[r["k"]]
        k["sent"] += 1
        if r.get("c") == 13:
            k["refused"] += 1
        elif r.get("c") is not None or "err" in r or r.get("s") != 200:
            k["other"] += 1
        elif r.get("p"):
            k["data"] += 1
            k["ms"].append(r["ms"])
        else:
            k["empty"] += 1
    out = {}
    for name, k in by.items():
        ms = k.pop("ms")
        k["median_ms_data"] = round(statistics.median(ms)) if ms else None
        out[name] = k
    return out


def main(transport=None) -> dict:
    out: dict = {"probe": "gf6", "ua": UA, "window_s": WINDOW_S, "gap_s": GAP_S,
                 "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "rows": []}
    kwargs = {"transport": transport} if transport is not None else {}
    t0 = clock()
    with httpx.Client(follow_redirects=False, timeout=60.0, headers={"user-agent": UA}, **kwargs) as client:
        i = 0
        while clock() - t0 < WINDOW_S:
            kind, dests, payload = plan(i)
            rec: dict = {"i": i, "t": round(clock() - t0), "k": kind, "d": "+".join(dests)}
            t1 = clock()
            try:
                r = client.post(HOST + RPC_PATH + QUERY, content=payload, headers={"content-type": CTYPE})
            except Exception as exc:  # noqa: BLE001
                rec["err"] = type(exc).__name__
                out["rows"].append(rec)
                i += 1
                sleep(GAP_S)
                continue
            text = r.text
            outcome = rpc_outcome(text) if r.status_code == 200 else {}
            rec.update({"s": r.status_code, "b": len(text), "ms": round((clock() - t1) * 1000)})
            rec.update(outcome)
            info = detail(text)
            if info:
                rec["rows"] = info["rows"]
                rec["lengths"] = info["lengths"]
                rec["span"] = [info["first"], info["last"]]
            signal = hard_signal(r.status_code, r.headers.get("location"), text, outcome, 0)
            out["rows"].append(rec)
            if signal in FATAL or (signal and signal.startswith("rpc_short")):
                rec["sig"] = signal
                out["stopped_by"] = {"signal": signal, "after_requests": i + 1, "at_s": rec["t"]}
                break
            i += 1
            sleep(GAP_S)
    out["sent"] = len(out["rows"])
    out["by_kind"] = summarize(out["rows"])
    return out


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:  # noqa: BLE001
        result = {"probe": "gf6", "crash": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
