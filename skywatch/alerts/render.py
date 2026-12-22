"""Alert texts: the Telegram cards and digest, and the email digest (ARCHITECTURE.md §8).

The functions turn display-ready ``DealView`` objects into strings and send nothing. Every value from the catalog,
the settings, a link or the telemetry is HTML-escaped. A Telegram message stays within 4096 UTF-16 code units of raw
HTML, which is stricter than Telegram's own limit on the text after entity parsing. A price is the cheapest of all
home airports; the flight lines name the one it starts from. Times are local to their airports.
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from ..colors import TIER_COLORS
from ..links import dashboard_nation_link
from ..scoring import round_half_up
from ..timeutil import ensure_utc
from ..words import plural

if TYPE_CHECKING:
    from ..catalog import Catalog
    from ..config import Settings
    from ..engine import ScoredTrip
    from ..models import Flight

_TELEGRAM_MAX_UNITS = 4096
_TOP_BAND_PCT = 30.0
_TIER_EMOJI = {"STEAL": "🚨", "GREAT_DEAL": "🔥", "GOOD_DEAL": "✅"}
_OTHER_EMOJI = "✈️"
_NUMBER_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_MINUS = "\u2212"  # the minus sign, not a hyphen
_ARROW = "→"
_DOT = "·"
_ELLIPSIS = "…"
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

# The email palette (the visual tokens of ARCHITECTURE.md §10).
_BG = "#060A12"
_PANEL = "#0D1422"
_CARD = "#0A101C"
_BORDER = "#1E293B"
_TEXT = "#E2E8F0"
_MUTED = "#94A3B8"
_FAINT = "#64748B"
_ACCENT = TIER_COLORS["STEAL"]
_BADGE = TIER_COLORS["TYPICAL"]
_SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace"


# ---- the view ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DealView:
    """One deal ready to display: names resolved, links built."""

    key: str  # trip key
    city_name: str
    nation: str
    iso2: str
    trip_label: str  # slot_label
    tier: str
    price_usd: int
    median: float  # the usual price
    drop_pct: float
    depart_date: str
    return_date: str
    days: int
    outbound: Flight
    inbound: Flight
    self_transfer: bool  # the trip may include a change to another ticket on the way
    home_airports: int  # len(settings.origins)
    booking_link: str | None  # the booking page at Kiwi.com
    google_flights_link: str
    dashboard_link: str | None

    @property
    def emoji(self) -> str:
        return _TIER_EMOJI.get(self.tier, _OTHER_EMOJI)

    @property
    def tier_label(self) -> str:
        return self.tier.replace("_", " ")

    @property
    def color(self) -> str:
        return TIER_COLORS[self.tier]


def build_deal_view(trip: ScoredTrip, catalog: Catalog, settings: Settings, dashboard_url: str | None) -> DealView:
    """The view of a scored trip with a fare.

    Raises ValueError for a trip without a fare, a usual price or a tier, or with a fare date that is not
    YYYY-MM-DD, and KeyError for a city that is not in the catalog.
    """
    fare, baseline, drop, tier = trip.fare, trip.baseline, trip.drop_pct, trip.tier
    if fare is None or baseline is None or drop is None or tier is None:
        raise ValueError(f"{trip.key} is not a scored trip with a fare")
    for day in (fare.depart_date, fare.return_date):
        date.fromisoformat(day)
    city = catalog.city(trip.city)
    nation = catalog.nation(city.iso2)
    return DealView(
        key=trip.key,
        city_name=city.name,
        nation=nation.name,
        iso2=nation.iso2,
        trip_label=trip.label,
        tier=tier,
        price_usd=fare.price_usd,
        median=float(baseline["median"]),
        drop_pct=drop,
        depart_date=fare.depart_date,
        return_date=fare.return_date,
        days=fare.days,
        outbound=fare.offer.outbound,
        inbound=fare.offer.inbound,
        self_transfer=trip.self_transfer,
        home_airports=len(settings.origins),
        booking_link=fare.offer.link,
        google_flights_link=fare.google_flights_link,
        dashboard_link=dashboard_nation_link(dashboard_url, nation.iso2),
    )


# ---- words and numbers ------------------------------------------------------------------------------------------


def number_word(n: int) -> str:
    """The count as a word from one to ten, else in digits."""
    return _NUMBER_WORDS[n - 1] if 1 <= n <= len(_NUMBER_WORDS) else str(n)


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _usd(amount: float) -> str:
    """Whole dollars, rounded half-up, with thousands separators: '$1,234'."""
    return f"${int(round_half_up(amount, 0)):,}"


def _drop(drop_pct: float) -> str:
    """The change against the usual price as a whole percent: a drop of 26.2 is '−26%'."""
    pct = int(round_half_up(abs(drop_pct), 0))
    if pct == 0:
        return "0%"
    return f"{_MINUS}{pct}%" if drop_pct > 0 else f"+{pct}%"


def _day(iso_day: str, *, weekday: bool = True) -> str:
    """'2027-06-03' as 'Thu Jun 3', or 'Jun 3' without the weekday."""
    d = date.fromisoformat(iso_day)
    text = f"{_MONTHS[d.month - 1]} {d.day}"
    return f"{_WEEKDAYS[d.weekday()]} {text}" if weekday else text


def _place(view: DealView) -> str:
    return f"{view.city_name}, {view.nation}"


def _cheapest(home_airports: int) -> str:
    """'cheapest of your six home airports': the count as a word with the noun that plural gives for it."""
    noun = plural(home_airports, "home airport").split(" ", 1)[1]
    return f"cheapest of your {number_word(home_airports)} {noun}"


def _dates(view: DealView) -> str:
    """'Thu Jun 3 → Sun Jun 6 · 4 days'."""
    return f"{_day(view.depart_date)} {_ARROW} {_day(view.return_date)} {_DOT} {plural(view.days, 'day')}"


def _clock(local: str) -> str:
    """'2027-04-08T23:10' as '11:10 PM'."""
    hour, minute = int(local[11:13]), local[14:16]
    return f"{hour % 12 or 12}:{minute} {'AM' if hour < 12 else 'PM'}"


def _duration(minutes: int) -> str:
    """345 as '5 h 45 min', 360 as '6 h', 50 as '50 min'."""
    hours, rest = divmod(minutes, 60)
    parts = ([f"{hours} h"] if hours else []) + ([f"{rest} min"] if rest or not hours else [])
    return " ".join(parts)


def _flight(name: str, flight: Flight) -> str:
    """'Out: Thu Jun 3, JFK 11:10 PM → KEF 8:55 AM (+1) · nonstop · 5 h 45 min · Icelandair'.

    The day is the one of the take-off, because a flight home often takes off the day before one is back home;
    (+1) counts the days from there.
    """
    shift = (date.fromisoformat(flight.arrives[:10]) - date.fromisoformat(flight.departs[:10])).days
    later = "" if shift == 0 else f" ({'+' if shift > 0 else _MINUS}{abs(shift)})"
    details = [
        "nonstop" if not flight.stops else plural(len(flight.stops), "stop"),
        _duration(flight.minutes),
        *([", ".join(flight.airlines)] if flight.airlines else []),
    ]
    return (
        f"{name}: {_day(flight.departs[:10])}, {flight.origin} {_clock(flight.departs)} {_ARROW} "
        f"{flight.dest} {_clock(flight.arrives)}{later} {_DOT} " + f" {_DOT} ".join(details)
    )


def _travel(view: DealView) -> list[str]:
    """The flights of both directions, and the remark about a self-transfer when one is possible."""
    lines = [_flight("Out", view.outbound), _flight("Back", view.inbound)]
    return [*lines, "Self-transfer possible"] if view.self_transfer else lines


def _run_time(now: datetime | None) -> str:
    if now is None:
        return ""
    t = ensure_utc(now)
    return f"{_WEEKDAYS[t.weekday()]} {_MONTHS[t.month - 1]} {t.day}, {t.year} {_DOT} {t:%H:%M} UTC"


def _truncate(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` UTF-16 units with an ellipsis, never inside an HTML entity."""
    if _utf16_units(text) <= limit:
        return text
    cut = text
    while cut and _utf16_units(cut) > limit - 1:
        cut = cut[:-1]
    amp = cut.rfind("&")
    if amp != -1 and ";" not in cut[amp:]:
        cut = cut[:amp]
    return cut + _ELLIPSIS


# ---- Telegram ---------------------------------------------------------------------------------------------------


def telegram_card(view: DealView) -> str:
    """One deal as a Telegram message (parse_mode=HTML)."""
    links = [f'<a href="{_esc(view.booking_link)}">Kiwi.com</a>'] if view.booking_link else []
    links.append(f'<a href="{_esc(view.google_flights_link)}">Google Flights</a>')
    if view.dashboard_link:
        links.append(f'<a href="{_esc(view.dashboard_link)}">SkyWatch</a>')
    lines = [
        f"{view.emoji} <b>{_esc(view.tier_label)}</b> {_DOT} <b>{_esc(_place(view))}</b>",
        f"{_esc(view.trip_label)} {_DOT} {_cheapest(view.home_airports)}",
        f"<b>{_usd(view.price_usd)}</b> (usually {_usd(view.median)}, {_drop(view.drop_pct)})",
        _dates(view),
        *map(_esc, _travel(view)),
        f" {_DOT} ".join(links),
    ]
    text = "\n".join(lines)
    if _utf16_units(text) <= _TELEGRAM_MAX_UNITS:
        return text
    # Only names far longer than any in the catalog get here: the first line as plain text, cut to the limit.
    return _truncate(_esc(f"{view.emoji} {view.tier_label} {_DOT} {_place(view)}"), _TELEGRAM_MAX_UNITS)


def _digest_line(view: DealView) -> str:
    dates = f"{_day(view.depart_date, weekday=False)} {_ARROW} {_day(view.return_date, weekday=False)}"
    if view.booking_link:
        link = f'<a href="{_esc(view.booking_link)}">Kiwi.com</a>'
    else:
        link = f'<a href="{_esc(view.google_flights_link)}">Google Flights</a>'
    return (
        f"{view.emoji} {_esc(_place(view))} {_DOT} {_esc(view.trip_label)} {_DOT} "
        f"<b>{_usd(view.price_usd)}</b> ({_drop(view.drop_pct)}) {_DOT} {dates} {_DOT} "
        f"from {_esc(view.outbound.origin)} {_DOT} {link}"
    )


def telegram_digest(rest: Sequence[DealView], *, total: int, dashboard_url: str | None) -> str:
    """One message that lists the deals without a card of their own, cut to fit 4096 UTF-16 units."""
    header = f"📋 <b>SkyWatch digest</b> {_DOT} {plural(len(rest), 'more deal')} this run ({total} total)"
    if rest:
        header += f" {_DOT} {_cheapest(rest[0].home_airports)}"
    tail = [f'<a href="{_esc(dashboard_url)}">Open the SkyWatch dashboard</a>'] if dashboard_url else []
    longest_overflow = f"{_ELLIPSIS} and {plural(len(rest), 'more deal')}"
    lines = [header]
    for view in rest:
        line = _digest_line(view)
        if _utf16_units("\n".join([*lines, line, longest_overflow, *tail])) > _TELEGRAM_MAX_UNITS:
            break
        lines.append(line)
    left = len(rest) - (len(lines) - 1)
    if left:
        lines.append(f"{_ELLIPSIS} and {plural(left, 'more deal')}")
    return "\n".join([*lines, *tail])


def telegram_messages(views: Sequence[DealView], *, max_cards: int, dashboard_url: str | None) -> list[str]:
    """A card for each of the first ``max_cards`` deals (at least one), then one digest of the rest."""
    cards = max(1, max_cards)
    messages = [telegram_card(view) for view in views[:cards]]
    if len(views) > cards:
        messages.append(telegram_digest(views[cards:], total=len(views), dashboard_url=dashboard_url))
    return messages


# ---- email ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EmailContent:
    subject: str
    html: str
    text: str


def email_subject(views: Sequence[DealView], mode: str = "live") -> str:
    """The subject line, such as 'SkyWatch: 2 new flight deals · best −26% Reykjavik, Long weekend'.

    Outside live mode it starts with '[MOCK] ' or '[DEMO] '. Raises ValueError without a deal.
    """
    if not views:
        raise ValueError("an alert email needs at least one deal")
    best = views[0]
    prefix = "" if mode == "live" else f"[{mode.upper()}] "
    return (
        f"{prefix}SkyWatch: {plural(len(views), 'new flight deal')} {_DOT} "
        f"best {_drop(best.drop_pct)} {best.city_name}, {best.trip_label}"
    )


def _bands(views: Sequence[DealView], min_drop_pct: float) -> list[tuple[str, list[DealView]]]:
    """The deals by drop band, the bigger drops first; a band without a deal is left out."""
    low = float(min_drop_pct)
    if low >= _TOP_BAND_PCT:
        return [(f"{low:g}% or more below the usual price", list(views))]
    bands = [
        (f"{_TOP_BAND_PCT:g}% or more below the usual price", [v for v in views if v.drop_pct >= _TOP_BAND_PCT]),
        (f"{low:g} to {_TOP_BAND_PCT:g}% below the usual price", [v for v in views if v.drop_pct < _TOP_BAND_PCT]),
    ]
    return [(label, items) for label, items in bands if items]


def _health_line(health: Mapping[str, Any] | None) -> str:
    """The run health of the recorder's interim view: status, reasons, requests and latency."""
    if not health:
        return "Run health: not available"
    parts = [f"Run health: {health.get('status') or 'unknown'}", *(str(r) for r in health.get("reasons") or ())]
    requests = health.get("requests") or {}
    if "total" in requests:
        parts.append(plural(int(requests["total"]), "request"))
    latency = health.get("latency_ms") or {}
    if latency.get("n"):
        parts.append(f"latency avg {latency.get('avg', 0)} ms / p95 {latency.get('p95', 0)} ms")
    return f" {_DOT} ".join(parts)


def _coverage_line(context: Mapping[str, Any]) -> str | None:
    coverage = context.get("coverage") or {}
    total = coverage.get("nations_total")
    if not total:
        return None
    text = f"Coverage: {coverage.get('live', 0)}/{plural(int(total), 'nation')} live"
    maturity = context.get("baseline_maturity_pct")
    if maturity is not None:
        text += f" {_DOT} baseline maturity {float(maturity):.1f}%"
    return text


def _button(href: str, label: str, *, fill: str | None) -> str:
    if fill:
        style = (
            f"display:inline-block;background-color:{fill};color:{_BG};font-family:{_SANS};font-size:13px;"
            "font-weight:700;line-height:16px;text-decoration:none;padding:10px 16px;border-radius:6px;"
        )
    else:
        style = (
            f"display:inline-block;border:1px solid {_BORDER};color:{_TEXT};font-family:{_SANS};font-size:13px;"
            "font-weight:600;line-height:16px;text-decoration:none;padding:9px 15px;border-radius:6px;"
        )
    return f'<a href="{_esc(href)}" target="_blank" style="{style}">{_esc(label)}</a>'


def _deal_html(v: DealView) -> str:
    links = [(v.booking_link, f"Book at Kiwi.com {_ARROW}")] if v.booking_link else []
    links.append((v.google_flights_link, "Google Flights"))
    if v.dashboard_link:
        links.append((v.dashboard_link, "Open in SkyWatch"))
    buttons = "&nbsp;&nbsp;".join(
        _button(href, label, fill=v.color if index == 0 else None) for index, (href, label) in enumerate(links)
    )
    travel = "<br>".join(map(_esc, _travel(v)))
    return f"""<tr><td style="padding:0 24px 14px 24px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{_CARD}" style="background-color:{_CARD};border:1px solid {_BORDER};border-left:4px solid {v.color};border-radius:10px;">
<tr>
<td valign="top" style="padding:14px 16px 8px 16px;">
<div style="font-family:{_SANS};font-size:11px;font-weight:700;letter-spacing:1px;color:{v.color};">{v.emoji} {_esc(v.tier_label)}</div>
<div style="font-family:{_SANS};font-size:16px;font-weight:600;line-height:22px;color:{_TEXT};padding-top:4px;">{_esc(_place(v))}</div>
<div style="font-family:{_SANS};font-size:13px;line-height:20px;color:{_MUTED};padding-top:2px;">{_esc(v.trip_label)} {_DOT} {_cheapest(v.home_airports)}</div>
<div style="font-family:{_SANS};font-size:13px;line-height:20px;color:{_MUTED};">{_dates(v)}</div>
<div style="font-family:{_SANS};font-size:12px;line-height:18px;color:{_FAINT};padding-top:2px;">{travel}</div>
</td>
<td valign="top" align="right" style="padding:14px 16px 8px 8px;white-space:nowrap;">
<div style="font-family:{_MONO};font-size:22px;font-weight:700;line-height:26px;color:{v.color};">{_usd(v.price_usd)}</div>
<div style="font-family:{_SANS};font-size:12px;line-height:18px;color:{_MUTED};">usually <span style="font-family:{_MONO};">{_usd(v.median)}</span></div>
<div style="font-family:{_MONO};font-size:13px;font-weight:700;line-height:18px;color:{_TEXT};">{_drop(v.drop_pct)}</div>
</td>
</tr>
<tr><td colspan="2" style="padding:6px 16px 14px 16px;">{buttons}</td></tr>
</table>
</td></tr>"""


def _email_html(views: Sequence[DealView], context: Mapping[str, Any], *, min_drop_pct: float) -> str:
    """The dark-mode digest: inline styles, table layout, the deals grouped by drop band."""
    title = plural(len(views), "new flight deal")
    best = views[0]
    preheader = f"{title} {_DOT} best {_drop(best.drop_pct)} {_place(best)} {_DOT} {best.trip_label}"
    sections: list[str] = []
    for label, items in _bands(views, min_drop_pct):
        sections.append(
            f"""<tr><td style="padding:18px 24px 10px 24px;">
<div style="font-family:{_SANS};font-size:12px;font-weight:700;letter-spacing:1px;color:{_MUTED};text-transform:uppercase;border-bottom:1px solid {_BORDER};padding-bottom:8px;">{_esc(label)} {_DOT} {plural(len(items), 'deal')}</div>
</td></tr>"""
        )
        sections.extend(_deal_html(v) for v in items)
    footer = [_esc(_health_line(context.get("health")))]
    coverage = _coverage_line(context)
    if coverage:
        footer.append(_esc(coverage))
    dashboard = context.get("dashboard_url")
    if dashboard:
        footer.append(f'<a href="{_esc(dashboard)}" style="color:{_MUTED};">Open the SkyWatch dashboard</a>')
    mode = str(context.get("mode") or "live")
    badge = ""
    if mode != "live":
        badge = f' <span style="font-family:{_MONO};font-size:11px;color:{_BADGE};">[{_esc(mode.upper())}]</span>'
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="supported-color-schemes" content="dark">
<title>SkyWatch {_DOT} {_esc(title)}</title>
</head>
<body style="margin:0;padding:0;background-color:{_BG};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:{_BG};">{_esc(preheader)}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{_BG}" style="background-color:{_BG};">
<tr><td align="center" style="padding:24px 12px;">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" bgcolor="{_PANEL}" style="width:100%;max-width:600px;background-color:{_PANEL};border:1px solid {_BORDER};border-radius:14px;">
<tr><td style="padding:22px 24px 6px 24px;">
<div style="font-family:{_MONO};font-size:13px;font-weight:700;letter-spacing:2px;color:{_ACCENT};">SKYWATCH{badge}</div>
<div style="font-family:{_SANS};font-size:22px;font-weight:700;line-height:30px;color:{_TEXT};padding-top:6px;">{_esc(title)}</div>
<div style="font-family:{_SANS};font-size:13px;line-height:20px;color:{_MUTED};">{_esc(_run_time(context.get("now")))}</div>
</td></tr>
{chr(10).join(sections)}
<tr><td style="padding:10px 24px 22px 24px;">
<div style="border-top:1px solid {_BORDER};padding-top:14px;font-family:{_SANS};font-size:12px;line-height:19px;color:{_FAINT};">{"<br>".join(footer)}</div>
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>
"""


def _email_text(views: Sequence[DealView], context: Mapping[str, Any], *, min_drop_pct: float) -> str:
    """The plain-text alternative of the digest, with the same content."""
    mode = str(context.get("mode") or "live")
    badge = "" if mode == "live" else f" [{mode.upper()}]"
    lines = [f"SkyWatch{badge} {_DOT} {plural(len(views), 'new flight deal')}"]
    run_time = _run_time(context.get("now"))
    if run_time:
        lines.append(run_time)
    for label, items in _bands(views, min_drop_pct):
        lines += ["", f"== {label} {_DOT} {plural(len(items), 'deal')} =="]
        for v in items:
            lines += [
                "",
                f"{v.emoji} {v.tier_label} {_DOT} {_place(v)}",
                f"   {v.trip_label} {_DOT} {_cheapest(v.home_airports)}",
                f"   {_usd(v.price_usd)} (usually {_usd(v.median)}, {_drop(v.drop_pct)})",
                f"   {_dates(v)}",
                *(f"   {line}" for line in _travel(v)),
            ]
            if v.booking_link:
                lines.append(f"   Kiwi.com: {v.booking_link}")
            lines.append(f"   Google Flights: {v.google_flights_link}")
            if v.dashboard_link:
                lines.append(f"   SkyWatch: {v.dashboard_link}")
    lines += ["", "--", _health_line(context.get("health"))]
    coverage = _coverage_line(context)
    if coverage:
        lines.append(coverage)
    if context.get("dashboard_url"):
        lines.append(f"Dashboard: {context['dashboard_url']}")
    return "\n".join(lines) + "\n"


def render_email(views: Sequence[DealView], context: Mapping[str, Any], *, min_drop_pct: float) -> EmailContent:
    """The subject, HTML and plain text of one run's digest. Raises ValueError without a deal."""
    subject = email_subject(views, str(context.get("mode") or "live"))
    return EmailContent(
        subject=subject,
        html=_email_html(views, context, min_drop_pct=min_drop_pct),
        text=_email_text(views, context, min_drop_pct=min_drop_pct),
    )
