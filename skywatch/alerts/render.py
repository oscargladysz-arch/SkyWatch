"""Alert rendering: Telegram HTML cards + digest, and the dark-mode email digest (ARCHITECTURE.md §8).

All functions here are pure: they turn display-ready ``DealView`` objects into strings. Every
dynamic value is HTML-escaped. Telegram messages are kept within 4096 UTF-16 code units of raw
HTML (stricter than Telegram's limit, which counts text after entity parsing).
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from ..colors import TIER_COLORS
from ..links import dashboard_nation_link, google_flights_link
from ..scoring import classify_tier, round_half_up
from ..timeutil import ensure_utc

if TYPE_CHECKING:
    from ..catalog import Catalog
    from ..engine import ScoredRoute

TELEGRAM_MAX_CHARS = 4096
STEAL_BAND_PCT = 30.0

TIER_EMOJI: dict[str, str] = {"STEAL": "🚨", "GREAT_DEAL": "🔥", "GOOD_DEAL": "✅"}
DEFAULT_EMOJI = "✈️"
TIER_LABEL: dict[str, str] = {
    "STEAL": "STEAL",
    "GREAT_DEAL": "GREAT DEAL",
    "GOOD_DEAL": "GOOD DEAL",
    "TYPICAL": "TYPICAL",
    "ABOVE_AVG": "ABOVE AVG",
    "OVERPRICED": "OVERPRICED",
}
MINUS = "−"  # typographic minus, as in "−34%"
ARROW = "→"
DOT = "·"
EN_DASH = "–"

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# Email palette (ARCHITECTURE.md §10 visual tokens).
BG = "#060A12"
PANEL = "#0D1422"
CARD = "#0A101C"
BORDER = "#1E293B"
TEXT = "#E2E8F0"
MUTED = "#94A3B8"
FAINT = "#64748B"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace"


def esc(value: object) -> str:
    """HTML-escape any value (quotes included, so it is safe inside attributes)."""
    return html.escape(str(value), quote=True)


def utf16_len(text: str) -> int:
    """Length in UTF-16 code units (how Telegram counts message length)."""
    return len(text.encode("utf-16-le")) // 2


# --------------------------------------------------------------------------- view model
@dataclass(frozen=True, slots=True)
class DealView:
    """Display-ready alert deal (all names resolved, links built)."""

    key: str
    origin: str
    city: str
    city_name: str
    nation: str
    iso2: str
    tier: str
    price_usd: int
    median: float
    drop_pct: float
    depart_date: str
    return_date: str
    nights: int
    window: str
    airline: str | None
    airline_name: str | None
    stops: int | None
    google_flights_link: str
    dashboard_link: str | None

    @property
    def emoji(self) -> str:
        return TIER_EMOJI.get(self.tier, DEFAULT_EMOJI)

    @property
    def tier_label(self) -> str:
        return TIER_LABEL.get(self.tier, self.tier)

    @property
    def color(self) -> str:
        return TIER_COLORS.get(self.tier, "#FBBF24")

    @property
    def route_label(self) -> str:
        return f"{self.origin} {ARROW} {self.city_name}, {self.nation}"


def build_deal_view(route: ScoredRoute, catalog: Catalog, dashboard_url: str | None) -> DealView:
    """Resolve names and links for a VERIFIED, fare-bearing scored route."""
    fare = route.fare
    if fare is None or route.drop_pct is None or route.baseline is None:
        raise ValueError(f"{route.key} is not an alertable deal")
    city = catalog.city(route.city)
    nation = catalog.nation(city.iso2)
    link = fare.google_flights_link or google_flights_link(
        route.origin, fare.dest_airport or city.code, fare.depart_date, fare.return_date
    )
    return DealView(
        key=route.key,
        origin=route.origin,
        city=city.code,
        city_name=city.name,
        nation=nation.name,
        iso2=nation.iso2,
        tier=route.tier or classify_tier(route.drop_pct),
        price_usd=fare.price_usd,
        median=float(route.baseline["median"]),
        drop_pct=float(route.drop_pct),
        depart_date=fare.depart_date,
        return_date=fare.return_date,
        nights=fare.nights,
        window=fare.window,
        airline=fare.airline,
        airline_name=catalog.airline_name(fare.airline),
        stops=fare.stops,
        google_flights_link=link,
        dashboard_link=dashboard_nation_link(dashboard_url, nation.iso2),
    )


# --------------------------------------------------------------------------- formatting
def fmt_usd(amount: float) -> str:
    """'$1,234' (rounded half-up to whole dollars)."""
    return f"${int(round_half_up(amount, 0)):,}"


def fmt_drop(drop_pct: float) -> str:
    """Price change vs median as a whole percent: a 34.2% drop renders as '−34%'."""
    pct = int(round_half_up(abs(drop_pct), 0))
    if pct == 0:
        return "0%"
    return f"{MINUS}{pct}%" if drop_pct > 0 else f"+{pct}%"


def fmt_day(iso_day: str, *, weekday: bool = True) -> str:
    """'2027-01-14' -> 'Thu Jan 14' (locale-independent)."""
    d = date.fromisoformat(iso_day[:10])
    text = f"{_MONTHS[d.month - 1]} {d.day}"
    return f"{_WEEKDAYS[d.weekday()]} {text}" if weekday else text


def fmt_nights(nights: int) -> str:
    return f"{nights} night" if nights == 1 else f"{nights} nights"


def fmt_trip(depart_date: str, return_date: str, nights: int) -> str:
    """'Thu Jan 14 → Mon Jan 18 · 4 nights'."""
    return f"{fmt_day(depart_date)} {ARROW} {fmt_day(return_date)} {DOT} {fmt_nights(nights)}"


def fmt_stops(stops: int | None) -> str | None:
    if stops is None:
        return None
    if stops == 0:
        return "nonstop"
    return "1 stop" if stops == 1 else f"{stops} stops"


def fmt_carrier(view: DealView) -> str:
    """'TAP Air Portugal (TP) · 1 stop' with graceful fallbacks."""
    if view.airline_name and view.airline:
        airline = f"{view.airline_name} ({view.airline})"
    else:
        airline = view.airline_name or view.airline or "Airline n/a"
    stops = fmt_stops(view.stops)
    return f"{airline} {DOT} {stops}" if stops else airline


def fmt_run_time(now: datetime | None) -> str:
    if now is None:
        return ""
    t = ensure_utc(now)
    return f"{_WEEKDAYS[t.weekday()]} {_MONTHS[t.month - 1]} {t.day}, {t.year} {DOT} {t:%H:%M} UTC"


def fmt_health(health: dict[str, Any] | None) -> str:
    """One-line run health from ``TelemetryRecorder.interim()`` (tolerant of partial shapes)."""
    if not health:
        return "Run health: n/a (telemetry unavailable)"
    parts = [f"Run health: {health.get('status') or 'n/a'}"]
    requests = health.get("requests")
    total = requests.get("total") if isinstance(requests, dict) else requests
    success = health.get("success_pct")
    if total is not None and int(total) == 0:
        parts.append("no provider requests recorded")
    elif success is not None and total is not None:
        parts.append(f"{float(success):.1f}% success over {int(total)} requests")
    elif success is not None:
        parts.append(f"{float(success):.1f}% success")
    latency = health.get("latency_ms")
    if isinstance(latency, dict) and latency.get("n", 1):
        parts.append(f"latency avg {int(latency.get('avg') or 0)} ms / p95 {int(latency.get('p95') or 0)} ms")
    return f" {DOT} ".join(parts)


def fmt_coverage(context: dict[str, Any]) -> str | None:
    coverage = context.get("coverage")
    if not isinstance(coverage, dict) or not coverage.get("nations_total"):
        return None
    maturity = context.get("baseline_maturity_pct")
    text = f"Coverage: {coverage.get('live', 0)}/{coverage['nations_total']} nations live"
    if maturity is not None:
        text += f" {DOT} baseline maturity {float(maturity):.1f}%"
    return text


# --------------------------------------------------------------------------- Telegram
def telegram_card(view: DealView) -> str:
    """One deal as a Telegram HTML message (parse_mode=HTML)."""
    links = [f'<a href="{esc(view.google_flights_link)}">Google Flights</a>']
    if view.dashboard_link:
        links.append(f'<a href="{esc(view.dashboard_link)}">SkyWatch</a>')
    lines = [
        f"{view.emoji} <b>{esc(view.tier_label)}</b> {DOT} <b>{esc(view.route_label)}</b>",
        f"<b>{esc(fmt_usd(view.price_usd))}</b> (was {esc(fmt_usd(view.median))} median, {esc(fmt_drop(view.drop_pct))})",
        esc(fmt_trip(view.depart_date, view.return_date, view.nights)),
        esc(fmt_carrier(view)),
        f" {DOT} ".join(links),
    ]
    text = "\n".join(lines)
    if utf16_len(text) <= TELEGRAM_MAX_CHARS:
        return text
    # Pathologically long names: fall back to a plain, truncated card (no markup to break).
    plain = esc(f"{view.emoji} {view.tier_label} {DOT} {view.route_label}")
    return _truncate_utf16(plain, TELEGRAM_MAX_CHARS)


def _digest_line(view: DealView) -> str:
    trip = f"{fmt_day(view.depart_date, weekday=False)} {ARROW} {fmt_day(view.return_date, weekday=False)}"
    return (
        f"{view.emoji} {esc(view.route_label)} {DOT} <b>{esc(fmt_usd(view.price_usd))}</b> "
        f"({esc(fmt_drop(view.drop_pct))}) {DOT} {esc(trip)} {DOT} "
        f'<a href="{esc(view.google_flights_link)}">Flights</a>'
    )


def telegram_digest(rest: Sequence[DealView], *, total: int, dashboard_url: str | None) -> str:
    """Summary message listing the deals that did not get their own card (fits 4096 chars)."""
    header = f"📋 <b>SkyWatch digest</b> {DOT} {len(rest)} more deal{'s' if len(rest) != 1 else ''} this run ({total} total)"
    tail = [f'<a href="{esc(dashboard_url)}">Open the SkyWatch dashboard</a>'] if dashboard_url else []
    reserve = f"… and {len(rest)} more"  # the longest possible overflow line
    lines = [header]
    for view in rest:
        line = _digest_line(view)
        if utf16_len("\n".join([*lines, line, reserve, *tail])) > TELEGRAM_MAX_CHARS:
            break
        lines.append(line)
    remaining = len(rest) - (len(lines) - 1)
    if remaining:
        lines.append(f"… and {remaining} more")
    return "\n".join([*lines, *tail])


def telegram_messages(views: Sequence[DealView], *, max_cards: int, dashboard_url: str | None) -> list[str]:
    """Top ``max_cards`` cards, plus one digest when there are more deals than that."""
    max_cards = max(1, int(max_cards))
    messages = [telegram_card(v) for v in views[:max_cards]]
    if len(views) > max_cards:
        messages.append(telegram_digest(views[max_cards:], total=len(views), dashboard_url=dashboard_url))
    return messages


def _truncate_utf16(text: str, limit: int) -> str:
    if utf16_len(text) <= limit:
        return text
    out = text
    while out and utf16_len(out) > limit - 1:
        out = out[:-1]
    # Never cut through an HTML entity.
    amp = out.rfind("&")
    if amp != -1 and ";" not in out[amp:]:
        out = out[:amp]
    return out + "…"


# --------------------------------------------------------------------------- email
@dataclass(frozen=True, slots=True)
class DropBand:
    low: float
    high: float | None  # exclusive upper bound; None = open-ended

    @property
    def label(self) -> str:
        if self.high is None:
            return f"{self.low:g}%+ below median"
        return f"{self.low:g}{EN_DASH}{self.high:g}% below median"

    def contains(self, drop_pct: float) -> bool:
        return drop_pct >= self.low and (self.high is None or drop_pct < self.high)


def drop_bands(min_drop_pct: float) -> list[DropBand]:
    """Email grouping: '30%+' and '<min>–30%' (a single open band when min >= 30)."""
    low = float(min_drop_pct)
    if low >= STEAL_BAND_PCT:
        return [DropBand(low, None)]
    return [DropBand(STEAL_BAND_PCT, None), DropBand(low, STEAL_BAND_PCT)]


def group_by_band(views: Sequence[DealView], min_drop_pct: float) -> list[tuple[DropBand, list[DealView]]]:
    """Non-empty bands in descending order; deals keep their (drop-desc) order."""
    bands = drop_bands(min_drop_pct)
    groups: list[tuple[DropBand, list[DealView]]] = [(b, []) for b in bands]
    for view in views:
        for band, items in groups:
            if band.contains(view.drop_pct):
                items.append(view)
                break
        else:
            groups[-1][1].append(view)
    return [(b, items) for b, items in groups if items]


@dataclass(frozen=True, slots=True)
class EmailContent:
    subject: str
    html: str
    text: str


def email_subject(views: Sequence[DealView], mode: str = "live") -> str:
    n = len(views)
    prefix = "" if mode == "live" else f"[{mode.upper()}] "
    best = views[0]
    return (
        f"{prefix}SkyWatch: {n} new flight deal{'s' if n != 1 else ''} {DOT} "
        f"best {fmt_drop(best.drop_pct)} {best.origin} {ARROW} {best.city_name}"
    )


def _button(href: str, label: str, *, fill: str | None) -> str:
    if fill:
        style = (
            f"display:inline-block;background-color:{fill};color:{BG};font-family:{SANS};font-size:13px;"
            "font-weight:700;line-height:16px;text-decoration:none;padding:10px 16px;border-radius:6px;"
        )
    else:
        style = (
            f"display:inline-block;border:1px solid {BORDER};color:{TEXT};font-family:{SANS};font-size:13px;"
            "font-weight:600;line-height:16px;text-decoration:none;padding:9px 15px;border-radius:6px;"
        )
    return f'<a href="{esc(href)}" target="_blank" style="{style}">{esc(label)}</a>'


def _deal_html(v: DealView) -> str:
    buttons = _button(v.google_flights_link, f"Google Flights {ARROW}", fill=v.color)
    if v.dashboard_link:
        buttons += "&nbsp;&nbsp;" + _button(v.dashboard_link, "Open in SkyWatch", fill=None)
    return f"""<tr><td style="padding:0 24px 14px 24px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{CARD}" style="background-color:{CARD};border:1px solid {BORDER};border-left:4px solid {v.color};border-radius:10px;">
<tr>
<td valign="top" style="padding:14px 16px 8px 16px;">
<div style="font-family:{SANS};font-size:11px;font-weight:700;letter-spacing:1px;color:{v.color};">{v.emoji} {esc(v.tier_label)}</div>
<div style="font-family:{SANS};font-size:16px;font-weight:600;line-height:22px;color:{TEXT};padding-top:4px;"><span style="font-family:{MONO};">{esc(v.origin)}</span> {ARROW} {esc(v.city_name)}, {esc(v.nation)}</div>
<div style="font-family:{SANS};font-size:13px;line-height:20px;color:{MUTED};padding-top:2px;">{esc(fmt_trip(v.depart_date, v.return_date, v.nights))}</div>
<div style="font-family:{SANS};font-size:13px;line-height:20px;color:{MUTED};">{esc(fmt_carrier(v))}</div>
</td>
<td valign="top" align="right" style="padding:14px 16px 8px 8px;white-space:nowrap;">
<div style="font-family:{MONO};font-size:22px;font-weight:700;line-height:26px;color:{v.color};">{esc(fmt_usd(v.price_usd))}</div>
<div style="font-family:{SANS};font-size:12px;line-height:18px;color:{MUTED};">was <span style="font-family:{MONO};">{esc(fmt_usd(v.median))}</span> median</div>
<div style="font-family:{MONO};font-size:13px;font-weight:700;line-height:18px;color:{TEXT};">{esc(fmt_drop(v.drop_pct))}</div>
</td>
</tr>
<tr><td colspan="2" style="padding:6px 16px 14px 16px;">{buttons}</td></tr>
</table>
</td></tr>"""


def email_html(views: Sequence[DealView], context: dict[str, Any], *, min_drop_pct: float) -> str:
    """Dark-mode HTML digest: inline CSS, table layout, grouped by drop band."""
    n = len(views)
    run_time = fmt_run_time(context.get("now"))
    title = f"{n} new flight deal{'s' if n != 1 else ''}"
    preheader = f"{title} {DOT} best {fmt_drop(views[0].drop_pct)} {views[0].route_label}"
    sections: list[str] = []
    for band, items in group_by_band(views, min_drop_pct):
        sections.append(
            f"""<tr><td style="padding:18px 24px 10px 24px;">
<div style="font-family:{SANS};font-size:12px;font-weight:700;letter-spacing:1px;color:{MUTED};text-transform:uppercase;border-bottom:1px solid {BORDER};padding-bottom:8px;">{esc(band.label)} {DOT} {len(items)}</div>
</td></tr>"""
        )
        sections.extend(_deal_html(v) for v in items)
    footer_lines = [fmt_health(context.get("health"))]
    coverage = fmt_coverage(context)
    if coverage:
        footer_lines.append(coverage)
    dashboard = context.get("dashboard_url")
    if dashboard:
        footer_lines.append(f'<a href="{esc(dashboard)}" style="color:{MUTED};">Open the SkyWatch dashboard</a>')
    footer_html = "<br>".join(line if line.startswith("<a ") else esc(line) for line in footer_lines)
    mode = context.get("mode") or "live"
    badge = (
        ""
        if mode == "live"
        else f' <span style="font-family:{MONO};font-size:11px;color:#FBBF24;">[{esc(str(mode).upper())}]</span>'
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="supported-color-schemes" content="dark">
<title>SkyWatch {DOT} {esc(title)}</title>
</head>
<body style="margin:0;padding:0;background-color:{BG};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:{BG};">{esc(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{BG}" style="background-color:{BG};">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" bgcolor="{PANEL}" style="width:100%;max-width:600px;background-color:{PANEL};border:1px solid {BORDER};border-radius:14px;">
<tr><td style="padding:22px 24px 6px 24px;">
<div style="font-family:{MONO};font-size:13px;font-weight:700;letter-spacing:2px;color:#00E676;">SKYWATCH{badge}</div>
<div style="font-family:{SANS};font-size:22px;font-weight:700;line-height:30px;color:{TEXT};padding-top:6px;">{esc(title)}</div>
<div style="font-family:{SANS};font-size:13px;line-height:20px;color:{MUTED};">{esc(run_time)}</div>
</td></tr>
{chr(10).join(sections)}
<tr><td style="padding:10px 24px 22px 24px;">
<div style="border-top:1px solid {BORDER};padding-top:14px;font-family:{SANS};font-size:12px;line-height:19px;color:{FAINT};">{footer_html}</div>
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>
"""


def email_text(views: Sequence[DealView], context: dict[str, Any], *, min_drop_pct: float) -> str:
    """Plain-text alternative of the email digest."""
    n = len(views)
    lines = [f"SkyWatch {DOT} {n} new flight deal{'s' if n != 1 else ''}"]
    run_time = fmt_run_time(context.get("now"))
    if run_time:
        lines.append(run_time)
    for band, items in group_by_band(views, min_drop_pct):
        lines += ["", f"== {band.label} ({len(items)}) =="]
        for v in items:
            lines += [
                "",
                f"{v.emoji} {v.tier_label}  {v.route_label}",
                f"   {fmt_usd(v.price_usd)} (was {fmt_usd(v.median)} median, {fmt_drop(v.drop_pct)})",
                f"   {fmt_trip(v.depart_date, v.return_date, v.nights)}",
                f"   {fmt_carrier(v)}",
                f"   Google Flights: {v.google_flights_link}",
            ]
            if v.dashboard_link:
                lines.append(f"   SkyWatch: {v.dashboard_link}")
    lines += ["", "--", fmt_health(context.get("health"))]
    coverage = fmt_coverage(context)
    if coverage:
        lines.append(coverage)
    if context.get("dashboard_url"):
        lines.append(f"Dashboard: {context['dashboard_url']}")
    return "\n".join(lines) + "\n"


def render_email(views: Sequence[DealView], context: dict[str, Any], *, min_drop_pct: float) -> EmailContent:
    """Subject, HTML and plain-text bodies for one run's digest (requires >= 1 deal)."""
    if not views:
        raise ValueError("render_email needs at least one deal")
    return EmailContent(
        subject=email_subject(views, str(context.get("mode") or "live")),
        html=email_html(views, context, min_drop_pct=min_drop_pct),
        text=email_text(views, context, min_drop_pct=min_drop_pct),
    )
