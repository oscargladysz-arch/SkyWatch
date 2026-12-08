"""Temporary probe v4: how much can one GitHub-hosted runner read from Google Flights, politely?

v3 showed that GetCalendarGraph answers an honest plain client for roughly the first five minutes
of a run and then refuses everything (short-form error envelope). This run measures what decides
the production design:

  http-fast   plain httpx, realistic request mix, 2 s between requests: is the cut-off time-based
              or count-based, how many lookups fit, and how long until a new window opens?
  http-slow   plain httpx, one request every 30 s, started 150 s late: same cut-off clock or not?
  browser     a real headless Chrome (Playwright, default "HeadlessChrome" user agent, no stealth):
              do search pages load on a runner, and do in-page calendar calls last longer?

Honest by design: self-identifying User-Agent (plain modes) or the browser's own default one, no
cookies carried in, no logins, no retries, sequential. A CAPTCHA / "unusual traffic" page, an HTTP
429/403 or a redirect ends the mode at once. An RPC refusal ends the request loop; the only thing
sent afterwards is a single check after 5, 15 and 30 minutes to see when service resumes.
Always exits 0 and prints one JSON object.

usage: gf_probe4.py <http-fast|http-slow|browser>
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import sys
import time
import urllib.parse

UA = "SkyWatch/1.0 (personal flight-deal monitor)"
HOST = "https://www.google.com"
RPC_PATH = "/_/FlightsFrontendUi/data/travel.frontend.flights.FlightsFrontendService/GetCalendarGraph"
QUERY = "?hl=en-US&gl=US&curr=USD"
CTYPE = "application/x-www-form-urlencoded;charset=UTF-8"
ORIGINS = ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"]
NEAR = "KEF KIN PTY SAL BZE ANU BGI GND UVF HAV MBJ SKB DOM SVD UIO PBM".split()
MID = "AMS BRU CPH ARN HEL LIM GRU CMN DSS RAI LUX MLA TLL RIX VNO GIG".split()
FAR = (
    "NRT ICN PEK DEL BKK SIN SYD AKL JNB CPT CAI ACC EZE SCL MVD LPB KTM DAC CMB MLE HAN PNH "
    "KUL CGK MNL TBS EVN ALA TAS FRU NAN DAR MPM LUN HRE TNR LAD WDH MRU SEZ ALG LJU SJJ BEG "
    "TGD TIA SKP LCA KIV"
).split()
# kind -> (destination pool, nights, first departure, last departure, outbound cap, return cap)
KINDS = {
    "b11": (FAR, 10, "2027-05-17", "2027-07-06", None, None),
    "b11b": (FAR[25:] + FAR[:25], 10, "2027-05-17", "2027-07-06", None, None),
    "b11x": (FAR[::-1], 13, "2027-05-17", "2027-07-03", None, None),
    "lw": (NEAR, 3, "2027-01-14", "2027-03-14", 360, 405),
    "b8": (MID, 7, "2027-05-17", "2027-07-09", 600, 645),
    "sb11": (MID + FAR, 10, "2027-03-04", "2027-03-04", None, None),
}
CYCLE = ["b11", "lw", "b11x", "b8", "sb11", "b11b"]
RECOVERY_WAITS = {"http-fast": [300, 600, 900], "http-slow": [], "browser": [300, 600]}

sleep = time.sleep  # replaced by the offline tests
clock = time.monotonic


# ---------------------------------------------------------------- request / response
def seg(frm, to, day, cap):
    return [[[[c, 0] for c in frm]], [[[c, 0] for c in to]], None, 0, None, None, day,
            [cap] if cap else None, None, None, None, None, None, None, 3]


def calgraph_body(origins, dests, d_from, d_to, nights, cap_out=None, cap_back=None) -> str:
    ret = (dt.date.fromisoformat(d_from) + dt.timedelta(days=nights)).isoformat()
    segs = [seg(origins, dests, d_from, cap_out), seg(dests, origins, ret, cap_back)]
    settings = [None, None, 1, None, [], 1, [1, 0, 0, 0], None, None, None, None, None, None, segs,
                None, None, None, 1]
    inner = [None, settings, [d_from, d_to], None, [nights, nights]]
    outer = json.dumps([None, json.dumps(inner, separators=(",", ":"))], separators=(",", ":"))
    return "f.req=" + urllib.parse.quote(outer, safe="")


def plan(i: int) -> tuple[str, str, str]:
    """(kind, destination, body) of the i-th request."""
    kind = CYCLE[i % len(CYCLE)]
    pool, nights, first, last, cap_out, cap_back = KINDS[kind]
    dest = pool[(i // len(CYCLE)) % len(pool)]
    return kind, dest, calgraph_body(ORIGINS, [dest], first, last, nights, cap_out, cap_back)


def rpc_outcome(text: str) -> dict:
    """code (error code or None), form ('long'/'short' for errors), priced, unpriced, min."""
    t = text.lstrip()
    if t.startswith(")]}'"):
        t = t[4:]
    dec = json.JSONDecoder()
    i, code, prices, unpriced, wrb = 0, None, [], 0, 0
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
            wrb += 1
            if len(row) > 2 and isinstance(row[2], str) and row[2]:
                try:
                    payload = json.loads(row[2])
                except ValueError:
                    continue
                for it in (payload[-1] if isinstance(payload, list) and payload else None) or []:
                    if not (isinstance(it, list) and it and isinstance(it[0], str)):
                        continue
                    try:
                        p = it[2][0][1]
                    except (TypeError, IndexError):
                        p = None
                    if isinstance(p, (int, float)) and p > 0:
                        prices.append(int(p))
                    else:
                        unpriced += 1
            elif len(row) > 5 and isinstance(row[5], list) and row[5]:
                code = row[5][0]
    out = {"c": code, "p": len(prices), "u": unpriced, "min": min(prices) if prices else None}
    if code is not None:
        out["f"] = "long" if "ErrorResponse" in text else "short"
    elif not wrb:
        out["f"] = "nowrb"
    return out


def hard_signal(status, location, text, outcome, long_streak) -> str | None:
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
    if status in (301, 302, 303, 307, 308):
        return "redirect_other"
    if outcome.get("f") == "short":
        return f"rpc_short_{outcome.get('c')}"
    if long_streak >= 4:
        return "rpc_long_streak"
    return None


FATAL = ("http_429", "redirect_bot_check", "bot_check_page", "http_401", "http_403", "redirect_other")


# ---------------------------------------------------------------- shared loop
def request_loop(send, out, *, limit, gap=None, interval=None, start_index=0, tag="w1"):
    """Send planned requests until `limit` or a hard signal. Returns (signal, rows sent)."""
    rows = out["rows"]
    t0 = out["_t0"]
    streak, signal, sent = 0, None, 0
    loop_start = clock()
    for n in range(limit):
        if interval is not None:
            target = loop_start + n * interval
            if target > clock():
                sleep(target - clock())
        elif n and gap:
            sleep(gap)
        i = start_index + n
        kind, dest, body = plan(i)
        row = {"i": i, "w": tag, "t": round(clock() - t0), "k": kind, "d": dest}
        t1 = clock()
        try:
            status, location, text = send(body)
        except Exception as exc:  # noqa: BLE001
            row.update({"err": type(exc).__name__, "ms": round((clock() - t1) * 1000)})
            rows.append(row)
            sent += 1
            continue
        outcome = rpc_outcome(text) if status == 200 else {}
        row.update({"s": status, "b": len(text), "ms": round((clock() - t1) * 1000)})
        row.update(outcome)
        if location:
            row["loc"] = location[:90]
        streak = streak + 1 if outcome.get("f") == "long" else 0
        signal = hard_signal(status, location, text, outcome, streak)
        if signal:
            row["sig"] = signal
            if signal in FATAL:
                row["snip"] = " ".join(text[:160].split())
        rows.append(row)
        sent += 1
        if signal:
            break
    return signal, sent


def recovery(send, out, waits, start_index):
    """After a refusal: one cheap check per wait. Returns seconds until service resumed, or None."""
    checks, waited = out.setdefault("recovery", []), 0
    body = calgraph_body(ORIGINS, ["KEF"], "2027-05-17", "2027-07-06", 10)
    for w in waits:
        sleep(w)
        waited += w
        t1 = clock()
        try:
            status, location, text = send(body)
        except Exception as exc:  # noqa: BLE001
            checks.append({"after_s": waited, "err": type(exc).__name__})
            continue
        outcome = rpc_outcome(text) if status == 200 else {}
        rec = {"after_s": waited, "s": status, "b": len(text), "ms": round((clock() - t1) * 1000)}
        rec.update(outcome)
        signal = hard_signal(status, location, text, outcome, 0)
        if signal:
            rec["sig"] = signal
        checks.append(rec)
        if signal in FATAL:
            return None
        if outcome.get("p"):
            return waited
    return None


def summarize(out):
    rows = out["rows"]
    out.pop("_t0", None)

    def stats(tag):
        sel = [r for r in rows if r.get("w") == tag]
        good = [r for r in sel if (r.get("p") or 0) > 0]
        return {
            "sent": len(sel),
            "with_data": len(good),
            "empty": sum(1 for r in sel if r.get("s") == 200 and r.get("c") is None and not r.get("p")),
            "err_long": sum(1 for r in sel if r.get("f") == "long"),
            "err_short": sum(1 for r in sel if r.get("f") == "short"),
            "first_t": sel[0]["t"] if sel else None,
            "last_t": sel[-1]["t"] if sel else None,
            "median_ms_data": sorted(r["ms"] for r in good)[len(good) // 2] if good else None,
            "by_kind": {k: [sum(1 for r in sel if r["k"] == k and (r.get("p") or 0) > 0),
                            sum(1 for r in sel if r["k"] == k)] for k in KINDS},
        }

    out["summary"] = {"w1": stats("w1")}
    if any(r.get("w") == "w2" for r in rows):
        out["summary"]["w2"] = stats("w2")
    return out


# ---------------------------------------------------------------- plain HTTP modes
def run_http(mode: str) -> dict:
    import httpx

    out: dict = {"probe": "gf4", "mode": mode, "ua": UA,
                 "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "rows": []}
    if mode == "http-slow":
        sleep(150)
    out["_t0"] = clock()
    out["utc_first"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    with httpx.Client(follow_redirects=False, timeout=90.0, headers={"user-agent": UA}) as client:
        def send(body):
            r = client.post(HOST + RPC_PATH + QUERY, content=body, headers={"content-type": CTYPE})
            return r.status_code, r.headers.get("location"), r.text

        if mode == "http-slow":
            signal, sent = request_loop(send, out, limit=24, interval=30.0)
        else:
            signal, sent = request_loop(send, out, limit=150, gap=2.0)
        out["cutoff"] = {"signal": signal, "after_requests": sent, "at_s": round(clock() - out["_t0"])}
        if signal and signal not in FATAL and RECOVERY_WAITS[mode]:
            resumed = recovery(send, out, RECOVERY_WAITS[mode], sent)
            out["resumed_after_s"] = resumed
            if resumed is not None:
                signal2, sent2 = request_loop(send, out, limit=60, gap=2.0, start_index=sent, tag="w2")
                out["cutoff2"] = {"signal": signal2, "after_requests": sent2}
    return summarize(out)


# ---------------------------------------------------------------- browser mode
def _varint(n: int) -> bytes:
    buf = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        buf.append(b | (0x80 if n else 0))
        if not n:
            return bytes(buf)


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
    out: dict = {"ds1": False, "rows": 0, "min": None, "origins": 0}
    for m in _DS.finditer(html):
        blob = m.group(1)
        if not re.search(r"key:\s*'ds:1'", blob):
            continue
        out["ds1"] = True
        d = re.search(r"data:(.*?), sideChannel", blob, re.S)
        if not d:
            break
        try:
            data = json.loads(d.group(1))
        except ValueError:
            out["ds1_json"] = False
            break
        prices, origins = [], set()
        for idx in (2, 3):
            try:
                group = data[idx][0]
            except (TypeError, IndexError):
                continue
            for row in group or []:
                out["rows"] += 1
                try:
                    origins.add(row[0][2][0][3])
                except (TypeError, IndexError):
                    pass
                try:
                    p = row[1][0][-1]
                except (TypeError, IndexError):
                    continue
                if isinstance(p, (int, float)) and p > 0:
                    prices.append(int(p))
        out["min"] = min(prices) if prices else None
        out["origins"] = len(origins)
        break
    return out


STATE_JS = """() => {
  const href = location.href;
  const text = document.body ? document.body.innerText : '';
  if (/\\/sorry\\//.test(href) || /unusual traffic/i.test(text)) return 'captcha';
  if (document.querySelector('iframe[src*="recaptcha"], #recaptcha, .g-recaptcha')) return 'captcha';
  if (/consent\\.google\\./.test(href) || /Before you continue/i.test(text)) return 'consent';
  if (/\\/travel\\/flights\\/unsupported/.test(href)) return 'unsupported';
  if (document.querySelector('div[role="link"][aria-label*="Total duration"]')) return 'results';
  if (/No results returned|No flights found|no options matching/i.test(text)) return 'noresults';
  return null;
}"""

FETCH_JS = """async ({url, body, timeoutMs}) => {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const r = await fetch(location.origin + url, {method: 'POST', body, credentials: 'same-origin',
      signal: ctl.signal, redirect: 'manual',
      headers: {'content-type': 'application/x-www-form-urlencoded;charset=UTF-8'}});
    const text = await r.text();
    return {status: r.status, type: r.type, text};
  } catch (e) {
    return {status: 0, type: 'error', text: '', error: String(e).slice(0, 80)};
  } finally {
    clearTimeout(timer);
  }
}"""


def run_browser(base: str = HOST, channel: str | None = "chrome") -> dict:
    from playwright.sync_api import sync_playwright

    out: dict = {"probe": "gf4", "mode": "browser",
                 "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                 "pages": [], "rows": []}
    out["_t0"] = clock()
    page_dests = ["KEF", "AMS", "LIM", "NRT", "KIN", "CPT", "DEL", "GRU"]

    with sync_playwright() as p:
        browser = None
        if channel:
            try:
                browser = p.chromium.launch(channel=channel, headless=True)
                out["channel"] = channel
            except Exception as exc:  # noqa: BLE001
                out["chrome_error"] = str(exc)[:120]
        if browser is None:
            browser = p.chromium.launch(headless=True)
            out["channel"] = "chromium"
        try:
            out["browser"] = browser.version
            context = browser.new_context(locale="en-US")
            if base != HOST:  # offline self-test: never touch another host
                allowed = urllib.parse.urlsplit(base).netloc
                context.route("**/*", lambda route: route.continue_()
                              if urllib.parse.urlsplit(route.request.url).netloc == allowed else route.abort())
            page = context.new_page()
            page.set_default_timeout(45000)

            def wait_state(timeout_s=30.0):
                deadline = time.monotonic() + timeout_s
                while time.monotonic() < deadline:
                    try:
                        state = page.evaluate(STATE_JS)
                        if state:
                            return state
                    except Exception:  # noqa: BLE001  (navigation in progress)
                        pass
                    page.wait_for_timeout(200)
                return "timeout"

            def load(dest):
                url = (base + "/travel/flights?tfs=" + tfs_param(ORIGINS, [dest], "2027-05-19", "2027-05-29")
                       + "&hl=en&gl=us&curr=USD")
                rec = {"d": dest, "t": round(clock() - out["_t0"])}
                t1 = time.monotonic()
                try:
                    resp = page.goto(url, wait_until="domcontentloaded")
                    rec["s"] = resp.status if resp else None
                    html = ""
                    try:
                        html = resp.text() if resp else ""
                    except Exception:  # noqa: BLE001
                        pass
                    rec["kb"] = len(html) // 1024
                    rec["state"] = wait_state()
                    if rec["state"] == "consent":
                        try:
                            page.get_by_role("button", name="Reject all").first.click(timeout=8000)
                            rec["consent_rejected"] = True
                            rec["state"] = wait_state()
                            html = page.content()
                        except Exception as exc:  # noqa: BLE001
                            rec["consent_error"] = str(exc)[:80]
                    rec.update(page_outcome(html))
                    rec["url"] = urllib.parse.urlsplit(page.url).path[:60]
                except Exception as exc:  # noqa: BLE001
                    rec["err"] = f"{type(exc).__name__}: {str(exc)[:100]}"
                rec["ms"] = round((time.monotonic() - t1) * 1000)
                out["pages"].append(rec)
                return rec

            def stop_now(rec):
                return rec.get("state") in ("captcha", "unsupported") or "err" in rec

            first = load(page_dests[0])
            try:
                ua = page.evaluate("() => navigator.userAgent")
                out["ua_headless"] = "Headless" in ua
                out["ua_major"] = (re.search(r"Chrome/(\d+)", ua) or [None, None])[1]
                out["webdriver"] = page.evaluate("() => navigator.webdriver")
                out["cookie_names"] = sorted({c["name"] for c in context.cookies()})[:12]
            except Exception:  # noqa: BLE001
                pass
            blocked = stop_now(first)
            if not blocked:
                for dest in page_dests[1:6]:
                    sleep(8)
                    if stop_now(load(dest)):
                        blocked = True
                        break
            out["pages_ok"] = sum(1 for r in out["pages"] if (r.get("rows") or 0) > 0)

            if not blocked:
                def send(body):
                    res = page.evaluate(FETCH_JS, {"url": RPC_PATH + QUERY, "body": body, "timeoutMs": 90000})
                    if res.get("error"):
                        raise RuntimeError(res["error"])
                    status = res["status"]
                    if res.get("type") == "opaqueredirect":
                        return 302, "(opaque redirect)", ""
                    return status, None, res.get("text") or ""

                signal, sent = request_loop(send, out, limit=150, gap=2.0)
                out["cutoff"] = {"signal": signal, "after_requests": sent, "at_s": round(clock() - out["_t0"])}
                if signal and signal not in FATAL:
                    resumed = recovery(send, out, RECOVERY_WAITS["browser"], sent)
                    out["resumed_after_s"] = resumed
                    if resumed is not None:
                        signal2, sent2 = request_loop(send, out, limit=40, gap=2.0, start_index=sent, tag="w2")
                        out["cutoff2"] = {"signal": signal2, "after_requests": sent2}
                if not signal or signal not in FATAL:
                    for dest in page_dests[6:8]:  # do search pages still load after the RPC loop?
                        sleep(8)
                        if stop_now(load(dest)):
                            break
        finally:
            browser.close()
    return summarize(out)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "http-fast"
    try:
        if mode == "browser":
            result = run_browser(sys.argv[2] if len(sys.argv) > 2 else HOST)
        else:
            result = run_http(mode)
    except Exception as exc:  # noqa: BLE001
        result = {"probe": "gf4", "mode": mode, "crash": f"{type(exc).__name__}: {str(exc)[:300]}"}
    print(json.dumps(result, separators=(",", ":")))
    sys.exit(0)
