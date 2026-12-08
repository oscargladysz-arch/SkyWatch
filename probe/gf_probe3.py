"""Temporary probe v3: what slow, polite request pace does Google Flights tolerate from a runner?

One mode per run (each matrix job has its own runner, so its own IP):

  cal-slow   six origins -> one city, 10 nights, 50-day range; one GetCalendarGraph every 20 s
  cal-light  one origin  -> one city,  7 nights, 14-day range; one GetCalendarGraph every 10 s
  page-tfs   plain GET of the public search page (tfs URL), six origins, one exact date pair, every 20 s

Honest by design: self-identifying User-Agent, no cookies carried in, no retries, sequential.
It STOPS at the first block signal (RPC error 9, HTTP 429/403, /sorry/ or /sgsync redirect,
CAPTCHA text) and always exits 0, printing one JSON object.

usage: gf_probe3.py <mode> [count] [interval_seconds]
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import sys
import time
import urllib.parse

import httpx

UA = "SkyWatch/1.0 (personal flight-deal monitor)"
HOST = "https://www.google.com"
RPC = HOST + "/_/FlightsFrontendUi/data/travel.frontend.flights.FlightsFrontendService/GetCalendarGraph"
QUERY = "?hl=en-US&gl=US&curr=USD"
ORIGINS = ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"]
DESTS = (
    "KEF AMS BRU CPH ARN HEL LUX MLA TLL RIX VNO KIV LJU SJJ BEG TGD TIA SKP LCA TBS "
    "EVN ALA TAS FRU DEL KTM DAC CMB MLE PEK ICN NRT BKK PNH HAN KUL SIN CGK MNL CMN "
    "ALG CAI DSS ACC EZE GRU SCL UIO LIM MVD BZE SAL PTY KIN ANU BGI GND UVF SYD AKL "
    "NAN JNB CPT WDH MRU SEZ DAR MPM LUN HRE TNR LAD"
).split()
DEFAULTS = {"cal-slow": (45, 20.0), "cal-light": (60, 10.0), "page-tfs": (30, 20.0)}


# ---------------------------------------------------------------- RPC request / response
def seg(origins, dests, date):
    return [[[[o, 0] for o in origins]], [[[d, 0] for d in dests]], None, 0, None, None, date,
            None, None, None, None, None, None, None, 3]


def calgraph_body(origins, dests, d_from, d_to, nights) -> str:
    ret = (dt.date.fromisoformat(d_from) + dt.timedelta(days=nights)).isoformat()
    segs = [seg(origins, dests, d_from), seg(dests, origins, ret)]
    settings = [None, None, 1, None, [], 1, [1, 0, 0, 0], None, None, None, None, None, None, segs,
                None, None, None, 1]
    inner = [None, settings, [d_from, d_to], None, [nights, nights]]
    outer = json.dumps([None, json.dumps(inner, separators=(",", ":"))], separators=(",", ":"))
    return "f.req=" + urllib.parse.quote(outer, safe="")


def rpc_outcome(text: str) -> tuple[int | None, int, int | None]:
    """(error code or None, priced dates, min price)."""
    t = text.lstrip()
    if t.startswith(")]}'"):
        t = t[4:]
    dec = json.JSONDecoder()
    i, code, prices = 0, None, []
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
            if not (isinstance(row, list) and row and row[0] == "wrb.fr"):
                continue
            if len(row) > 2 and isinstance(row[2], str) and row[2]:
                try:
                    payload = json.loads(row[2])
                except ValueError:
                    continue
                for it in (payload[-1] if isinstance(payload, list) and payload else None) or []:
                    try:
                        p = it[2][0][1]
                    except (TypeError, IndexError):
                        continue
                    if isinstance(p, (int, float)) and p > 0:
                        prices.append(int(p))
            elif len(row) > 5 and isinstance(row[5], list) and row[5]:
                code = row[5][0]
    return code, len(prices), (min(prices) if prices else None)


# ---------------------------------------------------------------- public page (tfs)
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _ld(field: int, payload: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(payload)) + payload


def _vi(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def tfs_param(origins, dests, depart, ret) -> str:
    def leg(frm, to, day):
        body = _ld(2, day.encode())
        for code in frm:
            body += _ld(13, _vi(1, 1) + _ld(2, code.encode()))
        for code in to:
            body += _ld(14, _vi(1, 1) + _ld(2, code.encode()))
        return _ld(3, body)

    msg = (_vi(1, 28) + _vi(2, 2) + leg(origins, dests, depart) + leg(dests, origins, ret)
           + _vi(8, 1) + _vi(9, 1) + _vi(14, 1) + _vi(19, 1))
    return base64.urlsafe_b64encode(msg).decode().rstrip("=")


_DS = re.compile(r"AF_initDataCallback\((\{.*?\})\);", re.S)


def page_outcome(html: str) -> dict:
    out: dict = {"ds1": False, "rows": 0, "min": None, "aria_rows": html.count("Total duration")}
    for m in _DS.finditer(html):
        blob = m.group(1)
        if "key: 'ds:1'" not in blob:
            continue
        out["ds1"] = True
        if "ErrorResponse" in blob:
            out["ds1_error"] = True
        d = re.search(r"data:(.*?), sideChannel", blob, re.S)
        if not d:
            break
        try:
            data = json.loads(d.group(1))
        except ValueError:
            out["ds1_json"] = False
            break
        prices = []
        for idx in (2, 3):
            try:
                group = data[idx][0]
            except (TypeError, IndexError):
                continue
            for row in group or []:
                out["rows"] += 1
                try:
                    p = row[1][0][-1]
                except (TypeError, IndexError):
                    continue
                if isinstance(p, (int, float)) and p > 0:
                    prices.append(int(p))
        out["min"] = min(prices) if prices else None
        break
    return out


# ---------------------------------------------------------------- run
def block_signal(status, location, text) -> str | None:
    low = text[:6000].lower()
    loc = location or ""
    if status == 429:
        return "http_429"
    if "/sorry/" in loc or "sgsync" in loc:
        return "redirect_bot_check"
    if "unusual traffic" in low or "captcha" in low:
        return "bot_check_page"
    if status in (401, 403):
        return f"http_{status}"
    return None


def main() -> dict:
    mode = sys.argv[1] if len(sys.argv) > 1 else "cal-slow"
    count, interval = DEFAULTS[mode]
    if len(sys.argv) > 2:
        count = int(sys.argv[2])
    if len(sys.argv) > 3:
        interval = float(sys.argv[3])
    out: dict = {"probe": "gf3", "mode": mode, "ua": UA, "count": count, "interval_s": interval,
                 "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "rows": []}
    t0 = time.monotonic()
    stop: str | None = None
    with httpx.Client(follow_redirects=False, timeout=90.0, headers={"user-agent": UA}) as client:
        for i in range(count):
            target = t0 + i * interval
            now = time.monotonic()
            if target > now:
                time.sleep(target - now)
            dest = DESTS[i % len(DESTS)]
            row: dict = {"i": i, "t": round(time.monotonic() - t0), "d": dest}
            t1 = time.monotonic()
            try:
                if mode == "page-tfs":
                    url = (HOST + "/travel/flights?tfs=" + tfs_param(ORIGINS, [dest], "2027-05-19", "2027-05-29")
                           + "&hl=en&gl=us&curr=USD")
                    r = client.get(url)
                elif mode == "cal-light":
                    r = client.post(RPC + QUERY, content=calgraph_body(["IAD"], [dest], "2027-05-17", "2027-05-30", 7),
                                    headers={"content-type": "application/x-www-form-urlencoded;charset=UTF-8"})
                else:
                    r = client.post(RPC + QUERY, content=calgraph_body(ORIGINS, [dest], "2027-05-17", "2027-07-05", 10),
                                    headers={"content-type": "application/x-www-form-urlencoded;charset=UTF-8"})
            except Exception as exc:  # noqa: BLE001
                row.update({"err": type(exc).__name__, "ms": round((time.monotonic() - t1) * 1000)})
                out["rows"].append(row)
                continue
            text = r.text
            loc = r.headers.get("location")
            row.update({"s": r.status_code, "b": len(r.content), "ms": round((time.monotonic() - t1) * 1000)})
            if loc:
                row["loc"] = loc[:90]
            if mode == "page-tfs":
                if r.status_code == 200:
                    row.update(page_outcome(text))
                    if i == 0:
                        out["first_title"] = (re.search(r"<title>(.*?)</title>", text, re.S) or [None, ""])[1][:120]
            else:
                code, priced, low = rpc_outcome(text)
                row.update({"c": code, "p": priced, "min": low})
                if code == 9:
                    stop = "rpc_error_9"
            sig = block_signal(r.status_code, loc, text)
            if sig:
                stop = sig
                row["snip"] = " ".join(text[:160].split())
            if mode == "page-tfs" and r.status_code in (301, 302, 303, 307, 308) and not stop:
                stop = "redirect_other"
            out["rows"].append(row)
            if stop:
                break
    rows = out["rows"]
    good = [r for r in rows if (r.get("p") or 0) > 0 or (r.get("rows") or 0) > 0]
    out["summary"] = {
        "sent": len(rows),
        "with_data": len(good),
        "error_13": sum(1 for r in rows if r.get("c") == 13),
        "error_9": sum(1 for r in rows if r.get("c") == 9),
        "stopped_by": stop,
        "stopped_at_i": rows[-1]["i"] if stop and rows else None,
        "seconds": round(time.monotonic() - t0),
        "median_ms_with_data": sorted(r["ms"] for r in good)[len(good) // 2] if good else None,
    }
    return out


if __name__ == "__main__":
    try:
        result = main()
    except Exception as exc:  # noqa: BLE001
        result = {"crash": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
