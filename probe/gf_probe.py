"""Temporary feasibility probe: can a GitHub-hosted runner read Google Flights price calendars?

Polite by design: an honest User-Agent, no cookies, paced request starts, small concurrency, at
most one retry of Google's transient soft error. It stops at the first block signal and always
exits 0, printing one JSON object to stdout.

usage: gf_probe.py [sequential_count] [parallel_count] [parallel_concurrency] [starts_per_second]
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import statistics
import sys
import time
import urllib.parse

import httpx

UA = "SkyWatch/1.0 (personal flight-deal monitor)"
RPC = "https://www.google.com/_/FlightsFrontendUi/data/travel.frontend.flights.FlightsFrontendService/"
QUERY = "?hl=en-US&gl=US&curr=USD"
HEADERS = {"user-agent": UA, "content-type": "application/x-www-form-urlencoded;charset=UTF-8"}
ORIGINS = ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"]


def _arg(i: int, default: float) -> float:
    return float(sys.argv[i]) if len(sys.argv) > i else default


SEQ = int(_arg(1, 30))
PAR = int(_arg(2, 60))
CONC = int(_arg(3, 4))
RATE = _arg(4, 1.5)
DESTS = (
    "KEF AMS BRU CPH ARN HEL LUX MLA TLL RIX VNO KIV LJU SJJ BEG TGD TIA SKP LCA TBS "
    "EVN ALA TAS ASB FRU DYU DEL KTM PBH DAC CMB MLE UBN PEK ICN NRT BKK VTE PNH HAN "
    "KUL SIN BWN CGK DIL MNL CMN ALG CAI DSS BJL CKY FNA ROB ABJ ACC LFW COO RAI DLA "
    "EZE LPB GRU SCL UIO ASU LIM PBM MVD BZE SAL PTY HAV KIN ANU BGI DOM GND SKB UVF "
    "SVD SYD AKL NAN HIR VLI APW TBU TRW PNI MAJ ROR INU FUN SSG LBV BZV TMS LAD ASM"
).split()


def seg(origins, dests, date, max_dur=None, classifier=3):
    return [
        [[[o, 0] for o in origins]],
        [[[d, 0] for d in dests]],
        None,
        0,
        None,
        None,
        date,
        [max_dur] if max_dur else None,
        None,
        None,
        None,
        None,
        None,
        None,
        classifier,
    ]


def settings(trip_type, segs, long_form=False, max_price=None):
    s = [
        None, None, trip_type, None, [], 1, [1, 0, 0, 0], [None, max_price] if max_price else None,
        None, None, None, None, None, segs, None, None, None, 1,
    ]
    if long_form:
        s += [None] * 10 + [0]
    return s


def plus(date: str, days: int) -> str:
    return (dt.date.fromisoformat(date) + dt.timedelta(days=days)).isoformat()


def calgraph(origins, dests, d_from, d_to, nights, max_dur=None):
    segs = [seg(origins, dests, d_from, max_dur), seg(dests, origins, plus(d_from, nights), max_dur)]
    return [None, settings(1, segs), [d_from, d_to], None, [nights, nights]]


def shopping(origins, dests, d_out, d_ret, max_price=None):
    segs = [seg(origins, dests, d_out, classifier=3), seg(dests, origins, d_ret, classifier=1)]
    return [[], settings(1, segs, long_form=True, max_price=max_price), 1, 1, 0, 1]


def encode(inner) -> str:
    outer = json.dumps([None, json.dumps(inner, separators=(",", ":"))], separators=(",", ":"))
    return "f.req=" + urllib.parse.quote(outer, safe="")


def frames(text: str) -> list:
    t = text.lstrip()
    if t.startswith(")]}'"):
        t = t[4:]
    dec = json.JSONDecoder()
    i, out = 0, []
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
            if isinstance(row, list) and row and row[0] == "wrb.fr" and len(row) > 2 and isinstance(row[2], str) and row[2]:
                try:
                    out.append(json.loads(row[2]))
                except ValueError:
                    pass
    return out


def cal_prices(payloads: list) -> list[int]:
    prices = []
    for payload in payloads:
        items = payload[-1] if isinstance(payload, list) and payload else None
        for it in items or []:
            try:
                p = it[2][0][1]
            except (TypeError, IndexError):
                continue
            if isinstance(p, (int, float)) and p > 0:
                prices.append(int(p))
    return prices


def shop_options(payloads: list) -> list[dict]:
    out = []
    for payload in payloads:
        for idx in (2, 3):
            try:
                group = payload[idx][0]
            except (TypeError, IndexError):
                continue
            for opt in group or []:
                try:
                    info = opt[0]
                    out.append(
                        {"price": opt[1][0][-1], "minutes": info[9], "stops": len(info[2]) - 1, "from": info[3], "to": info[6]}
                    )
                except (TypeError, IndexError):
                    continue
    return out


def block_signal(status: int, location: str | None, text: str) -> str | None:
    low = text[:4000].lower()
    if status == 429:
        return "http_429"
    if location and "/sorry/" in location:
        return "redirect_sorry"
    if "unusual traffic" in low or "/sorry/" in low or "captcha" in low:
        return "captcha_or_unusual_traffic"
    if status in (401, 403):
        return f"http_{status}"
    return None


class Probe:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.blocked: str | None = None
        self.block_detail: dict | None = None
        self.sent = 0
        self.soft_errors = 0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def _pace(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + 1.0 / RATE

    async def post(self, method: str, inner) -> dict:
        row: dict = {"skipped": True, "text": ""}
        for attempt in (1, 2):
            if self.blocked:
                return {"skipped": True, "text": ""}
            await self._pace()
            t0 = time.monotonic()
            try:
                r = await self.client.post(RPC + method + QUERY, content=encode(inner))
            except Exception as exc:  # noqa: BLE001
                self.sent += 1
                row = {"status": None, "error": type(exc).__name__, "ms": round((time.monotonic() - t0) * 1000), "text": ""}
                continue
            self.sent += 1
            text = r.text
            row = {"status": r.status_code, "bytes": len(r.content), "ms": round((time.monotonic() - t0) * 1000), "attempts": attempt, "text": text}
            sig = block_signal(r.status_code, r.headers.get("location"), text)
            if sig:
                self.blocked = sig
                self.block_detail = {
                    "signal": sig,
                    "status": r.status_code,
                    "location": (r.headers.get("location") or "")[:120],
                    "snippet": " ".join(text[:200].split()),
                }
                row["block"] = sig
                return row
            if r.status_code == 200 and "ErrorResponse" not in text[:600]:
                return row
            self.soft_errors += 1
            row["soft_error"] = True
            await asyncio.sleep(2.0)
        return row


def lat_stats(values: list[int]) -> dict:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50_ms": round(statistics.median(ordered)),
        "p90_ms": ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))],
        "max_ms": ordered[-1],
    }


async def burst(p: Probe, dests: list[str], concurrency: int) -> dict:
    sem = asyncio.Semaphore(concurrency)
    statuses: dict[str, int] = {}
    lat: list[int] = []
    counts = {"with_prices": 0, "empty_ok": 0, "soft_error_final": 0}
    first_fail: dict | None = None
    t0 = time.monotonic()

    async def one(i: int, dest: str) -> None:
        nonlocal first_fail
        async with sem:
            row = await p.post("GetCalendarGraph", calgraph(ORIGINS, [dest], "2027-05-17", "2027-07-05", 10))
        if row.get("skipped"):
            return
        text = row.pop("text", "")
        prices = cal_prices(frames(text))
        key = str(row.get("status") or row.get("error"))
        statuses[key] = statuses.get(key, 0) + 1
        lat.append(row.get("ms", 0))
        if prices:
            counts["with_prices"] += 1
        elif row.get("soft_error"):
            counts["soft_error_final"] += 1
        elif row.get("status") == 200:
            counts["empty_ok"] += 1
        if not prices and row.get("status") != 200 and first_fail is None:
            first_fail = {"i": i, "dest": dest, **row}

    await asyncio.gather(*(one(i, d) for i, d in enumerate(dests)))
    return {
        "concurrency": concurrency,
        "requested": len(dests),
        "statuses": statuses,
        **counts,
        **lat_stats(lat),
        "seconds": round(time.monotonic() - t0),
        "first_fail": first_fail,
    }


async def main() -> dict:
    out: dict = {
        "ua": UA,
        "rate_per_s": RATE,
        "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "tests": {},
    }
    today = dt.date.today()
    start = (today + dt.timedelta(days=21)).isoformat()
    limits = httpx.Limits(max_connections=max(4, CONC + 2))
    async with httpx.AsyncClient(follow_redirects=False, timeout=60.0, headers=HEADERS, limits=limits) as client:
        p = Probe(client)

        async def cal_test(name, origins, dests, d_from, d_to, nights, max_dur=None):
            row = await p.post("GetCalendarGraph", calgraph(origins, dests, d_from, d_to, nights, max_dur))
            prices = cal_prices(frames(row.pop("text", "")))
            row.update({"priced": len(prices), "min": min(prices) if prices else None})
            out["tests"][name] = row

        await cal_test("cal_iad_kef_3n", ["IAD"], ["KEF"], start, plus(start, 45), 3)
        await cal_test("cal_six_kef_3n_max360", ORIGINS, ["KEF"], start, plus(start, 45), 3, 360)
        await cal_test("cal_six_nrt_10n_any", ORIGINS, ["NRT", "HND"], "2027-05-17", "2027-07-05", 10)
        await cal_test("cal_six_nrt_10n_max600", ORIGINS, ["NRT", "HND"], "2027-05-17", "2027-07-05", 10, 600)

        for name, cap in (("shop_six_kef", None), ("shop_six_kef_cap", "from_min")):
            max_price = None
            if cap:
                base = out["tests"].get("shop_six_kef", {}).get("min")
                if not base:
                    continue
                max_price = int(base) + 5
            row = await p.post("GetShoppingResults", shopping(ORIGINS, ["KEF"], "2027-03-11", "2027-03-21", max_price))
            opts = shop_options(frames(row.pop("text", "")))
            priced = [o for o in opts if isinstance(o.get("price"), (int, float))]
            row.update(
                {
                    "max_price": max_price,
                    "options": len(opts),
                    "min": min((o["price"] for o in priced), default=None),
                    "origins": sorted({str(o["from"]) for o in opts})[:8],
                    "sample": opts[:2],
                }
            )
            out["tests"][name] = row

        if SEQ > 0:
            out["burst_sequential"] = await burst(p, DESTS[:SEQ], 1)
        if PAR > 0:
            out["burst_parallel"] = await burst(p, DESTS[SEQ : SEQ + PAR], CONC)
        out["requests_sent"] = p.sent
        out["soft_errors"] = p.soft_errors
        out["blocked"] = p.block_detail
    return out


if __name__ == "__main__":
    try:
        result = asyncio.run(main())
    except Exception as exc:  # noqa: BLE001
        result = {"crash": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
