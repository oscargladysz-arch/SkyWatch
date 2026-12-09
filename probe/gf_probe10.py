"""Temporary probe v10: are answers that end after about 22 s cut short, and does the source
answer the long-weekend cities and small airports that v9 did not get an answer for?

In v7 and v9 six answers ended after 22.2 to 22.3 s, and five of them had dates without a price,
while faster answers for similar airports were complete. If the source stops computing after
about 22 s and returns what it has, a date without a price in such an answer means "not
computed", not "no flight". This window asks three of them twice in a row (HAH, APW, VLI, the
same request as v9; the second answer is likely to come from the source's cache): if the second
answer prices a date the first left without a price, the first was cut short. Every answer keeps
its dates (depart, return, price or null), and the raw text of up to four slow answers with
unpriced dates is kept.

Then, interleaved: the eight long-weekend cities v9 got no answer for (outbound 360, return 405
minutes, three Thursdays, 3 nights) and the eight small airports it got no answer for (no limit).
Every refused case of that part is asked once more at the end.

Same honest client, pauses and stop rules as v7 to v9 (3 s after an answer, 5 s after a refusal,
270 s, at once at any hard signal). Always exits 0 and prints one JSON object.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import time

import httpx

from gf_probe4 import CTYPE, FATAL, HOST, QUERY, RPC_PATH, UA, hard_signal, rpc_outcome
from gf_probe5 import body
from gf_probe7 import GAP_S, MAX_DECLINED_ROW, MAX_ERROR_ROW, REFUSAL_GAP_S, WINDOW_S, classify

sleep = time.sleep  # replaced by the offline test
clock = time.monotonic

LW_RANGE = ("2027-02-04", "2027-02-18", 3, 360, 405)   # as in v9
TINY_RANGE = ("2027-05-17", "2027-05-19", 10)           # as in v7 to v9
SLOW_S = 20.0
TWICE = ["HAH", "APW", "VLI"]
LONG_WEEKEND = ["BZE", "SAL", "PTY+PAC", "HAV", "SKB", "UVF+SLU", "SVD", "KEF+RKV"]
TINY = ["TMS", "MSU", "SHO", "ROR", "JIB", "FUN", "INU", "MAJ"]


def case(kind: str, name: str, tag: str = "") -> dict:
    if kind == "lw":
        first, last, nights, cap_out, cap_back = LW_RANGE
        b = body(name.split("+"), first, last, nights, nights, cap_out, cap_back)
    else:
        first, last, nights = TINY_RANGE
        b = body(name.split("+"), first, last, nights, nights)
    return {"name": f"{kind}:{name}{tag}", "body": b, "retry": kind != "twice"}


def first_pass() -> list[dict]:
    out = []
    for name in TWICE:
        out.append(case("twice", name, "#1"))
        out.append(case("twice", name, "#2"))
    for k in range(max(len(LONG_WEEKEND), len(TINY))):
        if k < len(TINY):
            out.append(case("tiny", TINY[k]))
        if k < len(LONG_WEEKEND):
            out.append(case("lw", LONG_WEEKEND[k]))
    return out


def dates(text: str) -> list:
    """Every answer row as [depart, return, price or None]."""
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
                        status = it[3] if len(it) > 3 else None
                        rows.append([it[0], it[1], price if isinstance(price, (int, float)) and price > 0 else None, status])
    return rows


def main(transport=None) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    out: dict = {"probe": "gf10", "ua": UA, "window_s": WINDOW_S, "slow_s": SLOW_S,
                 "utc": now.isoformat(timespec="seconds"), "lw_range": list(LW_RANGE),
                 "tiny_range": list(TINY_RANGE), "rows": [], "kept": {}, "slow_partial": []}
    queue: list[tuple[dict, int]] = [(c, 1) for c in first_pass()]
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
                if stage == 1:            # the refused cases of the first pass, once more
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
            elapsed = clock() - t1
            text = r.text
            outcome = rpc_outcome(text) if r.status_code == 200 else {}
            kind = classify(r.status_code, outcome)
            rec.update({"o": kind, "s": r.status_code, "b": len(text), "ms": round(elapsed * 1000)})
            for key in ("c", "p", "u", "min"):
                if outcome.get(key) is not None:
                    rec[key] = outcome[key]
            if r.status_code == 200 and kind in ("found", "empty"):
                rec["dates"] = dates(text)
                if elapsed >= SLOW_S and outcome.get("u") and len(out["slow_partial"]) < 4:
                    out["slow_partial"].append({"n": item["name"], "ms": rec["ms"], "text": text[:4000]})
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
                if attempt == 1 and item["retry"]:
                    retry.append(item)
                elif attempt == 2:
                    twice.append(item["name"])
            if declined_row >= MAX_DECLINED_ROW:
                out["ended"] = "declined streak"
                break
            sleep(REFUSAL_GAP_S if kind == "refused" else GAP_S)
        out["cookie_names"] = sorted({c.name for c in client.cookies.jar})
    out["sent"] = len(out["rows"])
    asked = {r["n"] for r in out["rows"]}
    out["never_sent"] = [c["name"] for c in first_pass() if c["name"] not in asked]
    out["refused_twice"] = twice
    out["final"] = {r["n"]: r["o"] for r in out["rows"]}
    return out


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:  # noqa: BLE001
        result = {"probe": "gf10", "crash": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
