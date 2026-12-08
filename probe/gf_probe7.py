"""Temporary probe v7: three open questions before the provider is built, in one polite window.

1. Where exactly is the source's date horizon? (single dates about 310 to 345 days ahead)
2. Does the source know the catalog's newer airport codes, alone and next to an older code,
   and does a city with four arrival airports work?
3. How does it answer the smallest airports of the catalog?

Same honest client as v4 to v6 (self-identifying User-Agent, strictly sequential, redirects not
followed, nothing loaded into the cookie jar). Pauses like the planned provider: 3 s after an
answer, 5 s after a refusal. A refused case is asked once more later in the window, never more.
Stops at once at a hard refusal (short form), an HTTP block, a redirect or a bot-check page, and
also after 12 declined lookups in a row or 3 transport errors in a row. Keeps the raw text of the
answer shapes for which no test fixture exists yet (an all-unpriced answer, an answer without
rows, "invalid argument", anything unexpected). Always exits 0 and prints one JSON object.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import time

import httpx

from gf_probe4 import CTYPE, FATAL, HOST, QUERY, RPC_PATH, UA, hard_signal, rpc_outcome
from gf_probe5 import body, detail

WINDOW_S = 270.0
GAP_S = 3.0
REFUSAL_GAP_S = 5.0
MAX_DECLINED_ROW = 12
MAX_ERROR_ROW = 3
KEEP_CHARS = 4000

sleep = time.sleep  # replaced by the offline test
clock = time.monotonic

# (departure offset in days from today, nights): single dates around the supposed horizon
HORIZON = [(312, 3), (318, 3), (322, 3), (326, 3), (329, 3), (332, 3), (335, 3), (339, 3),
           (345, 3), (320, 13), (326, 7)]
# newer or doubtful codes; three departures of the post-graduation window, 10 nights
CODES = [["KTI"], ["PNH"], ["BSZ"], ["RMO"], ["SAI"], ["DSS"], ["NBJ", "LAD"], ["DEL", "DXN"],
         ["BOM", "NMI"], ["SYD", "WSI"], ["ARN", "BMA", "NYO", "VST"], ["UBN"], ["NQZ"]]
# the smallest airports of the catalog, most obscure first
TINY = ("FUN INU TRW MAJ PNI ASM HAH TMS MSU SHO PBH DIL SSG HIR VLI ROR APW TBU ASB JIB").split()
RANGE = ("2027-05-17", "2027-05-19", 10)


def cases(today: dt.date) -> list[dict]:
    out = []
    for off, nights in HORIZON:
        day = (today + dt.timedelta(days=off)).isoformat()
        out.append({"g": "h", "name": f"h{off}+{nights}", "d": ["KEF"],
                    "body": body(["KEF"], day, day, nights, nights)})
    first, last, nights = RANGE
    for dests in CODES:
        out.append({"g": "c", "name": "+".join(dests), "d": dests,
                    "body": body(dests, first, last, nights, nights)})
    for code in TINY:
        out.append({"g": "t", "name": code, "d": [code],
                    "body": body([code], first, last, nights, nights)})
    return out


def classify(status: int, outcome: dict) -> str:
    if status != 200:
        return f"http_{status}"
    code = outcome.get("c")
    if code == 13:
        return "refused"
    if code == 3:
        return "invalid"
    if code is not None:
        return f"code_{code}"
    if outcome.get("f") == "nowrb":
        return "unreadable"
    if outcome.get("p"):
        return "found"
    return "empty" if outcome.get("u") else "empty_norows"


def main(transport=None, today: dt.date | None = None) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    today = today or now.date()
    out: dict = {"probe": "gf7", "ua": UA, "window_s": WINDOW_S, "utc": now.isoformat(timespec="seconds"),
                 "today": today.isoformat(), "rows": [], "kept": {}}
    todo = cases(today)
    first_pass = [c for c in todo if c["g"] in ("h", "c")]
    tiny = [c for c in todo if c["g"] == "t"]
    # order: horizon and codes, their refused ones once more, the tiny airports, theirs once more
    queue: list[tuple[dict, int]] = [(c, 1) for c in first_pass]
    stage = 0
    retry: list[dict] = []
    kept: dict = out["kept"]
    set_cookie = 0
    declined_row = error_row = 0
    kwargs = {"transport": transport} if transport is not None else {}
    t0 = clock()
    with httpx.Client(follow_redirects=False, timeout=45.0, headers={"user-agent": UA}, **kwargs) as client:
        i = 0
        while True:
            if not queue:
                stage += 1
                if stage == 1:
                    queue = [(c, 2) for c in retry]
                    retry = []
                elif stage == 2:
                    queue = [(c, 1) for c in tiny]
                elif stage == 3:
                    queue = [(c, 2) for c in retry]
                    retry = []
                else:
                    out["ended"] = "all cases done"
                    break
                continue
            if clock() - t0 >= WINDOW_S:
                out["ended"] = "window"
                break
            case, attempt = queue.pop(0)
            rec: dict = {"i": i, "t": round(clock() - t0), "g": case["g"], "n": case["name"], "a": attempt}
            i += 1
            t1 = clock()
            try:
                r = client.post(HOST + RPC_PATH + QUERY, content=case["body"], headers={"content-type": CTYPE})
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
            for key in ("c", "f", "p", "u", "min"):
                if outcome.get(key) is not None:
                    rec[key] = outcome[key]
            info = detail(text)
            if info:
                rec["rows"] = info["rows"]
                rec["span"] = [info["first"], info["last"]]
            if "set-cookie" in r.headers:
                set_cookie += 1
            out["rows"].append(rec)
            # raw text of the shapes that have no fixture yet
            limit = {"empty": 2, "empty_norows": 3, "invalid": 2, "unreadable": 2}.get(kind)
            if limit is None and kind not in ("found", "refused"):
                limit = 3
            if limit and len(kept.setdefault(kind, [])) < limit:
                kept[kind].append({"n": case["name"], "s": r.status_code,
                                   "ct": r.headers.get("content-type"), "loc": r.headers.get("location"),
                                   "text": text[:KEEP_CHARS]})
            signal = hard_signal(r.status_code, r.headers.get("location"), text, outcome, 0)
            if signal in FATAL or (signal and signal.startswith("rpc_short")):
                rec["sig"] = signal
                out["ended"] = f"hard signal {signal}"
                break
            error_row = 0
            if kind in ("refused", "invalid"):
                declined_row += 1
            else:
                declined_row = 0
            if kind == "refused" and attempt == 1:
                retry.append(case)
            if declined_row >= MAX_DECLINED_ROW:
                out["ended"] = "declined streak"
                break
            sleep(REFUSAL_GAP_S if kind == "refused" else GAP_S)
        out["cookie_names"] = sorted({c.name for c in client.cookies.jar})
    out["set_cookie_responses"] = set_cookie
    out["sent"] = len(out["rows"])
    asked = {r["n"] for r in out["rows"]}
    out["never_sent"] = [c["name"] for c in todo if c["name"] not in asked]
    final: dict = {}
    for r in out["rows"]:
        final[r["n"]] = r["o"]
    out["final"] = final
    return out


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:  # noqa: BLE001
        result = {"probe": "gf7", "crash": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
