"""Temporary probe v8: which of the catalog's multi-airport city sets does the source answer?

v7 saw three sets refused twice in a row (DEL+DXN, SYD+WSI, ARN+BMA+NYO+VST) while single
airports around them were answered. This window asks, in the same shape as v7 (six origins,
departures 2027-05-17..19, 10 nights, no limit): those three sets with their parts, then the
catalog's other multi-airport sets, then every refused set once more, and at the end the main
airport alone for every set that was refused twice.

Same honest client and the same pauses and stop rules as v7 (3 s after an answer, 5 s after a
refusal, 270 s, at once at any hard signal). Always exits 0 and prints one JSON object.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import time

import httpx

from gf_probe4 import CTYPE, FATAL, HOST, QUERY, RPC_PATH, UA, hard_signal, rpc_outcome
from gf_probe5 import body, detail
from gf_probe7 import GAP_S, MAX_DECLINED_ROW, MAX_ERROR_ROW, REFUSAL_GAP_S, WINDOW_S, classify

sleep = time.sleep  # replaced by the offline test
clock = time.monotonic

RANGE = ("2027-05-17", "2027-05-19", 10)
# the three sets of v7, each followed by its parts
FIRST = ["DEL+DXN", "DEL", "DXN", "SYD+WSI", "SYD", "WSI", "ARN+BMA+NYO+VST", "ARN", "ARN+BMA",
         "ARN+NYO", "ARN+VST"]
# the catalog's other multi-airport sets, as the provider would send them
SETS = ["HND+NRT", "PVG+SHA", "ICN+GMP", "BKK+DMK", "SIN+XSP", "KUL+SZB", "CGK+HLP", "MEL+AVV",
        "GRU+CGH+VCP", "KIX+ITM+UKB", "BRU+CRL", "CAI+SPX", "JNB+HLA", "KEF+RKV", "PTY+PAC",
        "UVF+SLU", "TFU+CTU", "YIA+JOG", "NGO+NKM", "CTS+OKD", "CNF+PLU", "WDH+ERS", "EZE+AEP",
        "GIG+SDU", "PEK+PKX"]


def case(name: str) -> dict:
    first, last, nights = RANGE
    return {"name": name, "body": body(name.split("+"), first, last, nights, nights)}


def main(transport=None) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    out: dict = {"probe": "gf8", "ua": UA, "window_s": WINDOW_S, "utc": now.isoformat(timespec="seconds"),
                 "range": list(RANGE), "rows": [], "kept": {}}
    queue: list[tuple[dict, int]] = [(case(n), 1) for n in FIRST]
    stage = 0
    retry: list[dict] = []
    twice: list[str] = []
    kept: dict = out["kept"]
    declined_row = error_row = 0
    kwargs = {"transport": transport} if transport is not None else {}
    t0 = clock()
    with httpx.Client(follow_redirects=False, timeout=45.0, headers={"user-agent": UA}, **kwargs) as client:
        i = 0
        while True:
            if not queue:
                stage += 1
                if stage in (1, 3):       # the refused cases of the stage before, once more
                    queue, retry = [(c, 2) for c in retry], []
                elif stage == 2:
                    queue = [(case(n), 1) for n in SETS]
                elif stage == 4:          # main airport alone for the sets refused twice
                    asked = {r["n"] for r in out["rows"]}
                    mains = []
                    for name in twice:
                        main_airport = name.split("+")[0]
                        if "+" in name and main_airport not in asked and main_airport not in mains:
                            mains.append(main_airport)
                    queue = [(case(n), 1) for n in mains]
                else:
                    out["ended"] = "all cases done"
                    break
                continue
            if clock() - t0 >= WINDOW_S:
                out["ended"] = "window"
                break
            item, attempt = queue.pop(0)
            rec: dict = {"i": i, "t": round(clock() - t0), "n": item["name"], "a": attempt}
            i += 1
            t1 = clock()
            try:
                r = client.post(HOST + RPC_PATH + QUERY, content=item["body"], headers={"content-type": CTYPE})
            except Exception as exc:  # noqa: BLE001
                rec["o"] = "error"
                rec["err"] = type(exc).__name__
                out["rows"].append(rec)
                error_row += 1
                if error_row >= MAX_ERROR_ROW:
                    out["ended"] = "error streak"
                    break
                sleep(GAP_S)
                continue
            text = r.text
            outcome = rpc_outcome(text) if r.status_code == 200 else {}
            kind = classify(r.status_code, outcome)
            rec.update({"o": kind, "s": r.status_code, "b": len(text), "ms": round((clock() - t1) * 1000)})
            for key in ("c", "p", "u", "min"):
                if outcome.get(key) is not None:
                    rec[key] = outcome[key]
            info = detail(text)
            if info:
                rec["rows"] = info["rows"]
            out["rows"].append(rec)
            if kind not in ("found", "refused", "empty", "invalid") and len(kept.setdefault(kind, [])) < 3:
                kept[kind].append({"n": item["name"], "s": r.status_code, "ct": r.headers.get("content-type"),
                                   "loc": r.headers.get("location"), "text": text[:3000]})
            signal = hard_signal(r.status_code, r.headers.get("location"), text, outcome, 0)
            if signal in FATAL or (signal and signal.startswith("rpc_short")):
                rec["sig"] = signal
                out["ended"] = f"hard signal {signal}"
                break
            error_row = 0
            declined_row = declined_row + 1 if kind in ("refused", "invalid") else 0
            if kind == "refused":
                if attempt == 1:
                    retry.append(item)
                else:
                    twice.append(item["name"])
            if declined_row >= MAX_DECLINED_ROW:
                out["ended"] = "declined streak"
                break
            sleep(REFUSAL_GAP_S if kind == "refused" else GAP_S)
        out["cookie_names"] = sorted({c.name for c in client.cookies.jar})
    out["sent"] = len(out["rows"])
    asked = {r["n"] for r in out["rows"]}
    out["never_sent"] = [n for n in FIRST + SETS if n not in asked]
    out["refused_twice"] = twice
    out["final"] = {r["n"]: r["o"] for r in out["rows"]}
    return out


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:  # noqa: BLE001
        result = {"probe": "gf8", "crash": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
