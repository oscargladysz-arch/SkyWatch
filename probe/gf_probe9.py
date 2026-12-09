"""Temporary probe v9: does the source answer every destination of the one-city catalog that no
window has asked yet, and the long-weekend lookups with their travel-time limits?

The catalog was cut to one city per nation on 2026-12-09. Two kinds of lookups it depends on were
never measured: (A) its 15 long-weekend cities with the limits the provider sends (outbound 360,
return 405 minutes, three Thursdays, 3 nights; only REK was asked with limits before) and (B) 17
small airports without a limit (14 never asked, FUN, INU and MAJ refused once in v7). The two
lists are interleaved, so both get coverage if the window ends early; every refused case is asked
once more at the end.

Same honest client, pauses and stop rules as v7 and v8 (3 s after an answer, 5 s after a refusal,
270 s, at once at any hard signal). Always exits 0 and prints one JSON object.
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

LW_RANGE = ("2027-02-04", "2027-02-18", 3, 360, 405)   # three Thursdays, no blackout
TINY_RANGE = ("2027-05-17", "2027-05-19", 10)           # as in v7 and v8
# (A) the long-weekend cities, as the provider sends them (City.airports)
LONG_WEEKEND = ["UIO", "PBM", "BZE", "SAL", "PTY+PAC", "HAV", "MBJ", "ANU", "BGI", "DOM", "GND", "SKB",
                "UVF+SLU", "SVD", "KEF+RKV"]
# (B) small airports: never asked, then the three refused once in v7
TINY = ["HAH", "TMS", "MSU", "SHO", "PBH", "DIL", "SSG", "HIR", "VLI", "ROR", "APW", "TBU", "ASB", "JIB",
        "FUN", "INU", "MAJ"]


def case(kind: str, name: str) -> dict:
    if kind == "lw":
        first, last, nights, cap_out, cap_back = LW_RANGE
        b = body(name.split("+"), first, last, nights, nights, cap_out, cap_back)
    else:
        first, last, nights = TINY_RANGE
        b = body(name.split("+"), first, last, nights, nights)
    return {"name": f"{kind}:{name}", "body": b}


def interleaved() -> list[dict]:
    out = []
    for k in range(max(len(LONG_WEEKEND), len(TINY))):
        if k < len(TINY):
            out.append(case("tiny", TINY[k]))
        if k < len(LONG_WEEKEND):
            out.append(case("lw", LONG_WEEKEND[k]))
    return out


def main(transport=None) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    out: dict = {"probe": "gf9", "ua": UA, "window_s": WINDOW_S, "utc": now.isoformat(timespec="seconds"),
                 "lw_range": list(LW_RANGE), "tiny_range": list(TINY_RANGE), "rows": [], "kept": {}}
    queue: list[tuple[dict, int]] = [(c, 1) for c in interleaved()]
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
                if stage == 1:            # the refused cases, once more
                    queue, retry = [(c, 2) for c in retry], []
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
            if kind not in ("found", "refused") and len(kept.setdefault(kind, [])) < 3:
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
    out["never_sent"] = [c["name"] for c in interleaved() if c["name"] not in asked]
    out["refused_twice"] = twice
    out["final"] = {r["n"]: r["o"] for r in out["rows"]}
    return out


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:  # noqa: BLE001
        result = {"probe": "gf9", "crash": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
